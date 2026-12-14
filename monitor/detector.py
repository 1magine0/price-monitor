"""Порівняння попереднього стану товару з новим: про що варто повідомити.

Чиста логіка без мережі й бази, повністю покрита тестами.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from .db import Product
from .prices import ProductInfo


@dataclass(frozen=True)
class Rules:
    min_drop_percent: Decimal = Decimal(0)
    notify_on_rise: bool = False
    notify_stock: bool = True
    error_alert_after: int = 3

    @classmethod
    def from_settings(cls, settings) -> "Rules":
        return cls(settings.min_drop_percent, settings.notify_on_rise,
                   settings.notify_stock, settings.error_alert_after)


@dataclass(frozen=True)
class Alert:
    kind: str                      # drop / rise / back_in_stock / out_of_stock / error / recovered
    product_id: int
    title: str
    url: str
    currency: str | None = None
    old_price: Decimal | None = None
    new_price: Decimal | None = None
    percent: Decimal | None = None  # на скільки % змінилась ціна (завжди додатне)
    lowest_ever: bool = False       # найнижча ціна за весь час спостереження
    target_reached: bool = False
    target_price: Decimal | None = None
    in_stock: bool | None = None
    error: str | None = None

    @property
    def difference(self) -> Decimal | None:
        if self.old_price is None or self.new_price is None:
            return None
        return abs(self.old_price - self.new_price)


@dataclass
class CheckResult:
    alerts: list[Alert] = field(default_factory=list)
    changed: bool = False           # ціна, валюта чи наявність змінились — пишемо в історію
    lowest: Decimal | None = None   # нова найнижча ціна для збереження


def percent_change(old: Decimal, new: Decimal) -> Decimal:
    if old == 0:
        return Decimal(0)
    return (abs(old - new) / old * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def detect(prev: Product, info: ProductInfo, rules: Rules) -> CheckResult:
    new_price, currency = info.price.amount, info.price.currency
    title = info.title or prev.title
    base = dict(product_id=prev.id, title=title, url=prev.url, currency=currency,
                in_stock=info.in_stock)
    result = CheckResult()

    if prev.error_alerted:
        result.alerts.append(Alert("recovered", **base, new_price=new_price))

    # Перша перевірка, або магазин змінив валюту — це точка відліку, порівнювати нема з чим.
    first_time = prev.last_price is None
    currency_changed = (not first_time and prev.currency and currency and prev.currency != currency)
    if first_time or currency_changed:
        result.changed = True
        result.lowest = new_price
        return result

    old_price = prev.last_price
    lowest_before = prev.lowest_price if prev.lowest_price is not None else old_price
    result.lowest = min(lowest_before, new_price)
    result.changed = new_price != old_price or info.in_stock != prev.in_stock

    if new_price < old_price:
        pct = percent_change(old_price, new_price)
        target = prev.target_price
        target_reached = target is not None and new_price <= target < old_price
        if pct >= rules.min_drop_percent or target_reached:
            result.alerts.append(Alert(
                "drop", **base, old_price=old_price, new_price=new_price, percent=pct,
                lowest_ever=new_price < lowest_before, target_reached=target_reached,
                target_price=target))
    elif new_price > old_price and rules.notify_on_rise:
        result.alerts.append(Alert("rise", **base, old_price=old_price, new_price=new_price,
                                   percent=percent_change(old_price, new_price)))

    if rules.notify_stock and prev.in_stock is not None and info.in_stock is not None:
        if not prev.in_stock and info.in_stock:
            result.alerts.append(Alert("back_in_stock", **base, new_price=new_price))
        elif prev.in_stock and not info.in_stock:
            result.alerts.append(Alert("out_of_stock", **base, new_price=new_price))

    return result


def detect_failure(prev: Product, error: str, rules: Rules) -> Alert | None:
    """Одна помилка — це шум (сайт моргнув). Попереджаємо один раз після N помилок поспіль."""
    if prev.error_alerted or prev.fail_count + 1 < rules.error_alert_after:
        return None
    return Alert("error", product_id=prev.id, title=prev.title or prev.url, url=prev.url,
                 currency=prev.currency, old_price=prev.last_price, error=error)
