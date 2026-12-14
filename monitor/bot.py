"""Команди в Telegram: додати товар посиланням, список, історія, ціль, видалення, перевірка зараз."""

from __future__ import annotations

import logging
import re
import threading

from . import texts
from .checker import Monitor
from .config import Settings
from .db import Database
from .fetcher import FetchError
from .prices import PriceNotFound, parse_price
from .telegram import TelegramClient, TelegramError

log = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
COMMANDS = [
    ("list", "що відстежую"),
    ("check", "перевірити ціни зараз"),
    ("history", "історія ціни: /history 2"),
    ("target", "цільова ціна: /target 2 1500"),
    ("remove", "прибрати товар: /remove 2"),
    ("help", "як користуватися"),
    ("id", "мій Telegram ID"),
]


class Bot:
    def __init__(self, settings: Settings, db: Database, monitor: Monitor, client: TelegramClient):
        self.settings = settings
        self.db = db
        self.monitor = monitor
        self.client = client

    # ---------- обробка повідомлень ----------
    def handle_update(self, update: dict) -> None:
        message = update.get("message") or {}
        text = (message.get("text") or "").strip()
        chat_id = (message.get("chat") or {}).get("id")
        if not text or chat_id is None:
            return
        for reply in self.process(chat_id, text):
            self.client.send(chat_id, reply)

    def process(self, chat_id: int, text: str) -> list[str]:
        """Текст від користувача → список відповідей. Окремо від Telegram, щоб легко тестувати."""
        command, _, args = text.partition(" ")
        command = command.split("@")[0].lower() if command.startswith("/") else ""
        args = args.strip()

        if command == "/id":
            return [f"Ваш Telegram ID: <code>{chat_id}</code>"]
        if chat_id not in self.settings.chat_ids:
            return [texts.PRIVATE.format(chat_id=chat_id)]

        if command in ("/start", "/help"):
            return [texts.HELP]
        if command == "/list":
            return [texts.list_text(self.db.list_products())]
        if command == "/check":
            return self._check()
        if command == "/history":
            return [self._history(args)]
        if command == "/remove":
            return [self._remove(args)]
        if command == "/target":
            return [self._target(args)]
        if command == "/add" or (not command and URL_RE.search(text)):
            return [self._add(args if command else text)]
        if command:
            return ["Не знаю такої команди. /help — що я вмію."]
        return ["Надішліть посилання на сторінку товару, і я почну стежити за ціною. /help — усі команди."]

    # ---------- окремі команди ----------
    def _add(self, text: str) -> str:
        match = URL_RE.search(text)
        if not match:
            return "Після /add потрібне посилання на товар, наприклад:\n<code>/add https://… 1500</code>"
        rest = (text[:match.start()] + " " + text[match.end():]).strip()
        target = None
        if rest:
            try:
                target = parse_price(rest).amount
            except PriceNotFound:
                return "Не зрозумів цільову ціну. Приклад: <code>посилання 1500</code>"
        try:
            product, already = self.monitor.add(match.group(), target)
        except (FetchError, PriceNotFound) as exc:
            return f"❌ Не вдалося додати товар.\n{texts.escape(str(exc))}"
        return texts.added_text(product, texts.interval_text(self.settings.check_interval_sec), already)

    def _check(self) -> list[str]:
        result = self.monitor.run_round()
        return [texts.check_summary(result.checked, result.alerts, result.errors)]

    def _product_from(self, args: str):
        match = re.match(r"№?\s*(\d+)", args)
        if not match:
            return None, "Вкажіть номер товару зі списку /list, наприклад <code>2</code>."
        product = self.db.get_product(int(match.group(1)))
        if not product:
            return None, f"Товару №{match.group(1)} немає. Список — /list."
        return product, args[match.end():].strip()

    def _history(self, args: str) -> str:
        product, error = self._product_from(args)
        if not product:
            return error
        return texts.history_text(product, self.db.history(product.id, 10), self.settings.tz)

    def _remove(self, args: str) -> str:
        product, error = self._product_from(args)
        if not product:
            return error
        self.db.remove_product(product.id)
        return f"🗑 Більше не відстежую: {texts.link(product.title, product.url)}"

    def _target(self, args: str) -> str:
        product, rest = self._product_from(args)
        if not product:
            return rest
        if rest.lower() in ("off", "0", "-", "ні", "прибрати"):
            self.db.set_target(product.id, None)
            return f"Ціль для №{product.id} прибрано: повідомлю про будь-яке зниження."
        try:
            target = parse_price(rest).amount
        except PriceNotFound:
            return "Приклад: <code>/target 2 1500</code> або <code>/target 2 off</code>"
        self.db.set_target(product.id, target)
        money = texts.format_money(target, product.currency)
        if product.last_price is not None and product.last_price <= target:
            return f"🎯 Ціль ≤ {money} збережено. Ціна вже нижча: {texts.format_money(product.last_price, product.currency)}."
        return f"🎯 Повідомлю, коли ціна №{product.id} стане ≤ {money}."

    # ---------- цикл отримання повідомлень ----------
    def run_polling(self, stop: threading.Event) -> None:
        offset = None
        while not stop.is_set():
            try:
                updates = self.client.get_updates(offset, poll_timeout=25)
            except TelegramError as exc:
                log.warning("%s — повтор через 5 с", exc)
                stop.wait(5)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                try:
                    self.handle_update(update)
                except Exception:  # помилка в одній команді не повинна зупиняти бота
                    log.exception("Помилка обробки повідомлення")
