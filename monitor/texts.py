"""Тексти повідомлень у Telegram (HTML-розмітка)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from html import escape
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .db import HistoryPoint, Product
from .detector import Alert

NBSP = " "
_PREFIX = {"USD": "$", "GBP": "£"}
_SUFFIX = {"UAH": "₴", "EUR": "€", "PLN": "zł"}


def format_money(amount: Decimal | None, currency: str | None = None) -> str:
    """1999 → «1 999 ₴», 9.99 USD → «$9.99», 1299.5 → «1 299,50 ₴»."""
    if amount is None:
        return "—"
    amount = Decimal(amount)
    whole = amount == amount.to_integral_value()
    text = f"{int(amount):,}" if whole else f"{amount:,.2f}"
    if currency not in _PREFIX:  # гривня, євро: «1 299,50»; долар, фунт: «1,299.50»
        text = text.replace(",", NBSP).replace(".", ",")
    if currency in _PREFIX:
        return f"{_PREFIX[currency]}{text}"
    if currency in _SUFFIX:
        return f"{text}{NBSP}{_SUFFIX[currency]}"
    return f"{text}{NBSP}{currency}" if currency else text


def format_percent(value: Decimal) -> str:
    value = Decimal(value)
    text = f"{value.normalize():f}" if value != value.to_integral_value() else str(int(value))
    return text.replace(".", ",") + "%"


def plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def link(title: str, url: str) -> str:
    return f'<a href="{escape(url, quote=True)}">{escape(title or url)}</a>'


def shop_name(url: str) -> str:
    host = urlsplit(url).netloc
    return host[4:] if host.startswith("www.") else host


# --------------------------------------------------------------------------- #
# Сповіщення
# --------------------------------------------------------------------------- #
def alert_text(alert: Alert) -> str:
    money = lambda v: format_money(v, alert.currency)  # noqa: E731
    item = link(alert.title, alert.url)

    if alert.kind == "drop":
        lines = [f"📉 <b>Ціна знизилась на {format_percent(alert.percent)}</b>", item,
                 f"<s>{money(alert.old_price)}</s> → <b>{money(alert.new_price)}</b>"
                 f"  (−{money(alert.difference)})"]
        if alert.lowest_ever:
            lines.append("🏆 Найнижча ціна за весь час спостереження")
        if alert.target_reached:
            lines.append(f"🎯 Ваша ціль досягнута: ≤ {money(alert.target_price)}")
        if alert.in_stock is False:
            lines.append("⚠️ Але зараз товару немає в наявності")
        lines.append(f"🛒 {escape(shop_name(alert.url))}")
        return "\n".join(lines)

    if alert.kind == "rise":
        return (f"📈 <b>Ціна зросла на {format_percent(alert.percent)}</b>\n{item}\n"
                f"{money(alert.old_price)} → <b>{money(alert.new_price)}</b>  (+{money(alert.difference)})")

    if alert.kind == "back_in_stock":
        return f"✅ <b>Знову в наявності</b>\n{item}\nЦіна: <b>{money(alert.new_price)}</b>"

    if alert.kind == "out_of_stock":
        return f"🚫 <b>Товар закінчився</b>\n{item}\nОстання ціна: {money(alert.new_price)}"

    if alert.kind == "error":
        return (f"⚠️ <b>Не вдається перевірити ціну</b>\n{item}\n"
                f"Причина: {escape(alert.error or 'невідома')}\n"
                "Продовжу перевіряти за розкладом і напишу, коли все запрацює.")

    if alert.kind == "recovered":
        return f"🔁 <b>Перевірка знову працює</b>\n{item}\nЦіна: {money(alert.new_price)}"

    raise ValueError(f"Невідомий тип сповіщення: {alert.kind}")


# --------------------------------------------------------------------------- #
# Відповіді на команди
# --------------------------------------------------------------------------- #
HELP = (
    "👋 <b>Монітор цін</b>\n"
    "Я перевіряю ціни на товари за розкладом і пишу, коли ціна знижується "
    "або товар знову з'являється в наявності.\n\n"
    "<b>Як додати товар:</b> надішліть посилання на сторінку товару.\n"
    "Можна одразу з цільовою ціною: <code>посилання 1500</code>\n\n"
    "/list — що відстежую\n"
    "/history 2 — історія ціни товару №2\n"
    "/target 2 1500 — повідомити, коли ціна ≤ 1500 (<code>/target 2 off</code> — прибрати)\n"
    "/remove 2 — більше не відстежувати\n"
    "/check — перевірити все зараз\n"
    "/id — ваш Telegram ID"
)

PRIVATE = ("🔒 Це приватний бот. Ваш Telegram ID: <code>{chat_id}</code>\n"
           "Якщо ви власник, додайте його в CHAT_IDS у файлі .env і перезапустіть бота.")


def added_text(product: Product, interval_text: str, already: bool = False) -> str:
    money = lambda v: format_money(v, product.currency)  # noqa: E731
    head = "ℹ️ Цей товар уже відстежую" if already else "✅ Додано до відстеження"
    lines = [f"{head} — №{product.id}", link(product.title, product.url),
             f"Зараз: <b>{money(product.last_price)}</b>"]
    if product.in_stock is False:
        lines.append("Зараз немає в наявності — повідомлю, коли з'явиться.")
    if product.target_price is not None:
        if product.last_price is not None and product.last_price <= product.target_price:
            lines.append(f"🎯 Ціна вже нижча за ціль {money(product.target_price)}.")
        else:
            lines.append(f"🎯 Ціль: ≤ {money(product.target_price)}")
    lines.append(f"Перевіряю {interval_text} і напишу, щойно ціна знизиться.")
    return "\n".join(lines)


def interval_text(seconds: int) -> str:
    if seconds < 60:
        return f"кожні {seconds} с"
    minutes = seconds // 60
    if minutes % 60 == 0:
        hours = minutes // 60
        return "щогодини" if hours == 1 else f"кожні {hours} год"
    return f"кожні {minutes} хв"


def list_text(products: list[Product]) -> str:
    if not products:
        return "Список порожній. Надішліть посилання на товар, щоб почати відстежувати ціну."
    n = len(products)
    lines = [f"📋 <b>Відстежую {n} {plural(n, 'товар', 'товари', 'товарів')}</b>", ""]
    for p in products:
        money = lambda v: format_money(v, p.currency)  # noqa: E731
        details = [f"<b>{money(p.last_price)}</b>" if p.last_price is not None else "ще не перевірено"]
        if p.lowest_price is not None and p.last_price is not None and p.lowest_price < p.last_price:
            details.append(f"мін. {money(p.lowest_price)}")
        if p.target_price is not None:
            details.append(f"ціль ≤ {money(p.target_price)}")
        if p.in_stock is False:
            details.append("немає в наявності")
        lines.append(f"{p.id}. {link(p.title, p.url)}")
        lines.append("    " + " · ".join(details))
        if p.last_error:
            lines.append(f"    ⚠️ остання перевірка: {escape(p.last_error[:120])}")
    lines += ["", "/history № — історія · /target № ціна — ціль · /remove № — прибрати"]
    return "\n".join(lines)


def history_text(product: Product, points: list[HistoryPoint], tz: ZoneInfo) -> str:
    if not points:
        return f"Історія для «{escape(product.title)}» поки порожня."
    lines = ["🗂 <b>Історія ціни</b>", link(product.title, product.url), ""]
    # points відсортовані від нових до старих
    for i, point in enumerate(points):
        older = points[i + 1] if i + 1 < len(points) else None
        when = point.checked_at.astimezone(tz).strftime("%d.%m %H:%M")
        row = f"{when} — {format_money(point.price, point.currency)}"
        if older and older.currency == point.currency and older.price != point.price:
            diff = point.price - older.price
            sign = "−" if diff < 0 else "+"
            row += f"  ({sign}{format_money(abs(diff), point.currency)})"
        if point.in_stock is False:
            row += " · немає в наявності"
        lines.append(row)
    if product.lowest_price is not None:
        lines += ["", f"Найнижча: {format_money(product.lowest_price, product.currency)}"]
    return "\n".join(lines)


def check_summary(checked: int, alerts: int, errors: int) -> str:
    if checked == 0:
        return "Список порожній, перевіряти нічого."
    text = f"🔎 Перевірено {checked} {plural(checked, 'товар', 'товари', 'товарів')}: "
    if alerts:
        text += f"{alerts} {plural(alerts, 'зміна', 'зміни', 'змін')}, сповіщення вище."
    else:
        text += "змін немає."
    if errors:
        text += f"\n⚠️ Не вдалося перевірити: {errors}. Подробиці в /list."
    return text


def format_dt(dt: datetime, tz: ZoneInfo) -> str:
    return dt.astimezone(tz).strftime("%d.%m.%Y %H:%M")
