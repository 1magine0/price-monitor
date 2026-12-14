"""Перевірка цін: додавання товару, один прохід по списку, фоновий цикл за розкладом."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from decimal import Decimal
from typing import Callable

from .db import Database, Product
from .detector import Alert, Rules, detect, detect_failure
from .fetcher import FetchError, Fetcher, validate_url
from .prices import PriceNotFound, extract_product
from .texts import alert_text

log = logging.getLogger(__name__)

# куди відправити готовий текст сповіщення; у боті — в Telegram, без токена — у консоль
Notify = Callable[[str], None]


@dataclass
class RoundResult:
    checked: int = 0
    alerts: int = 0
    errors: int = 0


class Monitor:
    def __init__(self, db: Database, fetcher: Fetcher, rules: Rules, notify: Notify,
                 allow_local_urls: bool = False):
        self.db = db
        self.fetcher = fetcher
        self.rules = rules
        self.notify = notify
        self.allow_local_urls = allow_local_urls
        self._round_lock = threading.Lock()  # плановий прохід і /check не йдуть одночасно

    # ---------- додавання ----------
    def add(self, url: str, target: Decimal | None = None,
            selector: str | None = None) -> tuple[Product, bool]:
        """Перевіряє сторінку і додає товар. Повертає (товар, чи був він уже в списку).

        Кидає FetchError / PriceNotFound з поясненням для користувача.
        """
        url = validate_url(url, self.allow_local_urls)
        existing = next((p for p in self.db.list_products() if p.url == url), None)
        if existing:
            if target is not None:
                self.db.set_target(existing.id, target)
            return self.db.get_product(existing.id), True

        info = extract_product(self.fetcher.get(url), selector)
        product = self.db.add_product(url, info.title, selector, target)
        self.db.save_success(product.id, title=info.title, price=info.price.amount,
                             currency=info.price.currency, in_stock=info.in_stock,
                             lowest=info.price.amount, changed=True)
        log.info("Додано №%s %s — %s %s (%s)", product.id, info.title, info.price.amount,
                 info.price.currency or "", info.source)
        return self.db.get_product(product.id), False

    # ---------- перевірка ----------
    def check_product(self, product: Product) -> tuple[list[Alert], bool]:
        """Повертає (сповіщення, чи була помилка). Стан товару зберігається в базі."""
        try:
            info = extract_product(self.fetcher.get(product.url), product.selector)
        except (FetchError, PriceNotFound) as exc:
            alert = detect_failure(product, str(exc), self.rules)
            self.db.save_failure(product.id, str(exc), alerted=alert is not None)
            log.warning("№%s %s: %s", product.id, product.url, exc)
            return ([alert] if alert else []), True

        result = detect(product, info, self.rules)
        self.db.save_success(product.id, title=info.title, price=info.price.amount,
                             currency=info.price.currency, in_stock=info.in_stock,
                             lowest=result.lowest, changed=result.changed)
        if result.changed:
            stock = {True: "в наявності", False: "немає в наявності", None: "наявність невідома"}
            log.info("№%s %s: %s → %s %s, %s", product.id, info.title, product.last_price,
                     info.price.amount, info.price.currency or "", stock[info.in_stock])
        return result.alerts, False

    def run_round(self, product_ids: list[int] | None = None) -> RoundResult:
        with self._round_lock:
            summary = RoundResult()
            for product in self.db.list_products():
                if product_ids and product.id not in product_ids:
                    continue
                # товар могли видалити, поки йшла перевірка попередніх
                current = self.db.get_product(product.id)
                if current is None:
                    continue
                try:
                    alerts, failed = self.check_product(current)
                except Exception:  # одна несподівана помилка не повинна зупиняти весь прохід
                    log.exception("Неочікувана помилка при перевірці №%s", product.id)
                    alerts, failed = [], True
                summary.checked += 1
                summary.errors += int(failed)
                for alert in alerts:
                    if alert.kind not in ("error", "recovered"):
                        summary.alerts += 1
                    self._send(alert)
            return summary

    def _send(self, alert: Alert) -> None:
        try:
            self.notify(alert_text(alert))
        except Exception:
            log.exception("Не вдалося надіслати сповіщення про №%s", alert.product_id)

    def loop(self, interval_sec: int, stop: threading.Event) -> None:
        """Фоновий цикл: прохід, пауза, прохід… Зупиняється, коли встановлено stop."""
        log.info("Перевірка цін кожні %s с", interval_sec)
        while not stop.is_set():
            result = self.run_round()
            if result.checked:
                level = logging.INFO if result.alerts or result.errors else logging.DEBUG
                log.log(level, "Перевірено %s, сповіщень %s, помилок %s",
                        result.checked, result.alerts, result.errors)
            stop.wait(interval_sec)
