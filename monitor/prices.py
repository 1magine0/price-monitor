"""Розбір ціни, назви і наявності товару зі сторінки магазину.

Чиста логіка без мережі, тож усе тут покрито тестами.

Ціну шукаємо в такому порядку:
  1. CSS-селектор, якщо його вказали для товару (найточніше для конкретного магазину);
  2. JSON-LD розмітка schema.org/Product (її мають більшість сучасних магазинів для Google);
  3. мікророзмітка itemprop="price";
  4. мета-теги product:price:amount / og:price:amount.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup


class PriceNotFound(ValueError):
    """На сторінці не знайшлося ціни жодним зі способів."""


@dataclass(frozen=True)
class Price:
    amount: Decimal
    currency: str | None  # ISO-код: UAH, USD, EUR … або None, якщо не вдалося визначити


@dataclass(frozen=True)
class ProductInfo:
    title: str
    price: Price
    in_stock: bool | None  # None — магазин не повідомляє наявність
    source: str            # звідки взяли ціну: selector / json-ld / microdata / meta


# --------------------------------------------------------------------------- #
# Ціна з тексту
# --------------------------------------------------------------------------- #
CURRENCY_MARKERS = [
    # порядок важливий: довші позначення раніше
    ("грн", "UAH"), ("₴", "UAH"), ("uah", "UAH"),
    ("usd", "USD"), ("$", "USD"),
    ("eur", "EUR"), ("€", "EUR"),
    ("gbp", "GBP"), ("£", "GBP"),
    ("pln", "PLN"), ("zł", "PLN"),
]

_SPACES = re.compile(r"[\s    ]+")
# «1 299,50» (тисячі через пробіл) або «1299» / «1,299.50» / «12.5»; два числа поспіль
# («2499 1999» — стара і нова ціна в одному блоці) не склеюються в одне.
_NUMBER = re.compile(r"\d{1,3}(?:[ '’]\d{3})+(?:[.,]\d{1,2})?(?!\d)|\d+(?:[.,]\d+)*")


def detect_currency(text: str) -> str | None:
    low = text.lower()
    for marker, code in CURRENCY_MARKERS:
        if marker in low:
            return code
    return None


def _normalize_number(token: str) -> Decimal:
    """«1 299,50» / «1.299,50» / «1,299.50» / «12.5» → Decimal."""
    token = _SPACES.sub("", token).replace("'", "").replace("’", "")
    has_dot, has_comma = "." in token, "," in token

    if has_dot and has_comma:
        # десятковий роздільник — той, що стоїть останнім
        dec, thou = ("," , ".") if token.rfind(",") > token.rfind(".") else (".", ",")
        token = token.replace(thou, "").replace(dec, ".")
    elif has_dot or has_comma:
        sep = "." if has_dot else ","
        parts = token.split(sep)
        if len(parts) > 2 or len(parts[-1]) == 3:
            token = "".join(parts)              # 1.299 / 1,299,000 — роздільник тисяч
        else:
            token = ".".join(parts)              # 12,99 / 12.5 — десятковий
    try:
        return Decimal(token)
    except InvalidOperation:
        raise PriceNotFound(f"Не вдалося розібрати число «{token}»") from None


def parse_price(text: str | int | float | Decimal, currency: str | None = None) -> Price:
    """Текст ціни з сайту → Price. Валюту беремо з тексту, якщо її не передали окремо.

    >>> parse_price("1 299 грн")
    Price(amount=Decimal('1299'), currency='UAH')
    """
    if isinstance(text, (int, float, Decimal)):
        amount, text = Decimal(str(text)), ""
    else:
        text = str(text)
        match = _NUMBER.search(_SPACES.sub(" ", text))
        if not match:
            raise PriceNotFound(f"У тексті «{text.strip()[:60]}» немає ціни")
        amount = _normalize_number(match.group())
    if amount < 0:
        raise PriceNotFound("Від'ємна ціна")
    if amount == amount.to_integral_value():
        amount = amount.quantize(Decimal(1))  # «2499.00» і «2499» — та сама ціна
    currency = (currency or "").strip().upper() or None
    return Price(amount, currency or detect_currency(text))


# --------------------------------------------------------------------------- #
# Наявність
# --------------------------------------------------------------------------- #
_IN_STOCK = ("instock", "in stock", "в наявності", "є в наявності", "в наличии",
             "limitedavailability", "onlineonly", "presale", "preorder")
_OUT_OF_STOCK = ("outofstock", "out of stock", "soldout", "sold out", "немає в наявності",
                 "нет в наличии", "закінчився", "discontinued")


def parse_availability(value: str | None) -> bool | None:
    if not value:
        return None
    low = value.lower().replace("https://schema.org/", "").replace("http://schema.org/", "")
    if any(m in low for m in _OUT_OF_STOCK):
        return False
    if any(m in low for m in _IN_STOCK):
        return True
    return None


# --------------------------------------------------------------------------- #
# Розбір сторінки
# --------------------------------------------------------------------------- #
def _clean(text: str | None) -> str:
    return _SPACES.sub(" ", text or "").strip()


def _iter_json_ld(soup: BeautifulSoup):
    for tag in soup.find_all("script", type="application/ld+json"):
        raw = tag.string or tag.get_text()
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            continue  # кривий JSON у магазині не повинен ламати розбір
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                yield item
                for key in ("@graph", "mainEntity", "itemListElement"):
                    if key in item:
                        stack.append(item[key])


def _is_product(item: dict) -> bool:
    types = item.get("@type")
    types = types if isinstance(types, list) else [types]
    return any(t in ("Product", "ProductGroup") for t in types)


def _offer_price(offers) -> tuple[Price, bool | None] | None:
    offers = offers if isinstance(offers, list) else [offers]
    found = []
    for offer in offers:
        if not isinstance(offer, dict):
            continue
        value = offer.get("price")
        if value in (None, ""):
            value = offer.get("lowPrice")           # AggregateOffer: беремо мінімальну
        if value in (None, ""):
            spec = offer.get("priceSpecification")
            if isinstance(spec, list):
                spec = spec[0] if spec else None
            value = spec.get("price") if isinstance(spec, dict) else None
        if value in (None, ""):
            continue
        try:
            price = parse_price(value, offer.get("priceCurrency"))
        except PriceNotFound:
            continue
        found.append((price, parse_availability(offer.get("availability"))))
    if not found:
        return None
    # кілька пропозицій (варіанти, продавці) — найнижча ціна
    return min(found, key=lambda p: p[0].amount)


def _from_json_ld(soup: BeautifulSoup):
    for item in _iter_json_ld(soup):
        if _is_product(item) and "offers" in item:
            result = _offer_price(item["offers"])
            if result:
                return result[0], result[1], _clean(item.get("name"))
    return None


def _from_microdata(soup: BeautifulSoup):
    tag = soup.find(attrs={"itemprop": "price"})
    if not tag:
        return None
    value = tag.get("content") or tag.get_text()
    cur_tag = soup.find(attrs={"itemprop": "priceCurrency"})
    currency = (cur_tag.get("content") or cur_tag.get_text()).strip() if cur_tag else None
    av_tag = soup.find(attrs={"itemprop": "availability"})
    availability = (av_tag.get("href") or av_tag.get("content") or av_tag.get_text()) if av_tag else None
    name_tag = soup.find(attrs={"itemprop": "name"})
    name = (name_tag.get("content") or name_tag.get_text()) if name_tag else ""
    return parse_price(value, currency or None), parse_availability(availability), _clean(name)


def _from_meta(soup: BeautifulSoup):
    for prop in ("product:price:amount", "og:price:amount"):
        tag = soup.find("meta", attrs={"property": prop})
        if tag and tag.get("content"):
            cur = soup.find("meta", attrs={"property": prop.replace("amount", "currency")})
            av = soup.find("meta", attrs={"property": "product:availability"})
            return (parse_price(tag["content"], cur.get("content") if cur else None),
                    parse_availability(av.get("content") if av else None), "")
    return None


def _from_selector(soup: BeautifulSoup, selector: str):
    tag = soup.select_one(selector)
    if not tag:
        raise PriceNotFound(f"Селектор «{selector}» нічого не знайшов на сторінці")
    return parse_price(tag.get("content") or tag.get_text()), None, ""


def _page_title(soup: BeautifulSoup) -> str:
    og = soup.find("meta", attrs={"property": "og:title"})
    if og and og.get("content"):
        return _clean(og["content"])
    h1 = soup.find("h1")
    if h1 and _clean(h1.get_text()):
        return _clean(h1.get_text())
    return _clean(soup.title.get_text()) if soup.title else ""


def extract_product(html: str, selector: str | None = None) -> ProductInfo:
    """HTML сторінки товару → назва, ціна, наявність. Кидає PriceNotFound, якщо ціни немає."""
    soup = BeautifulSoup(html, "html.parser")
    strategies = [("selector", lambda: _from_selector(soup, selector))] if selector else []
    strategies += [("json-ld", lambda: _from_json_ld(soup)),
                   ("microdata", lambda: _from_microdata(soup)),
                   ("meta", lambda: _from_meta(soup))]

    errors = []
    for name, strategy in strategies:
        try:
            result = strategy()
        except PriceNotFound as exc:
            if name == "selector":
                raise  # селектор задали явно — краще чесна помилка, ніж ціна з іншого місця
            errors.append(str(exc))
            continue
        if result:
            price, in_stock, title = result
            if price.currency is None:
                price = Price(price.amount, detect_currency(soup.get_text(" ")[:5000]))
            return ProductInfo(title or _page_title(soup) or "Без назви", price, in_stock, name)

    hint = f" ({'; '.join(errors)})" if errors else ""
    raise PriceNotFound("Ціну не знайдено: на сторінці немає розмітки schema.org чи мета-тегів "
                        "з ціною. Додайте товар з CSS-селектором ціни" + hint)
