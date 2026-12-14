"""Вигадана історія цін для скріншотів: python -m monitor.demo_seed [--clear]

Додає товари №2–4 демо-магазину (http://127.0.0.1:8000) з історією за останні два тижні,
щоб /list і /history не були порожніми. Товар №1 (мишку) лишає, щоб на відео додати його
посиланням. Справжні товари не зачіпає.
"""

from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from decimal import Decimal

from .config import ConfigError, load_settings
from .db import Database, utcnow
from .demo_shop import PRODUCTS, ShopState

# зміни ціни відносно початкової: (днів тому, множник)
STORY = {
    2: [(12, Decimal("1.05")), (6, Decimal("0.95")), (2, Decimal("1"))],
    3: [(11, Decimal("1")), (5, Decimal("0.97")), (1, Decimal("1"))],
    4: [(10, Decimal("1.1")), (3, Decimal("1"))],
}
TARGETS = {2: Decimal(3500)}


def demo_url(port: int, product_id: int) -> str:
    return f"http://127.0.0.1:{port}/product/{product_id}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m monitor.demo_seed")
    p.add_argument("--clear", action="store_true", help="прибрати товари демо-магазину")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--env", default=".env")
    args = p.parse_args(argv)
    try:
        settings = load_settings(args.env)
    except ConfigError as exc:
        print(f"Помилка в налаштуваннях: {exc}", file=sys.stderr)
        return 2
    db = Database(settings.db_path)
    urls = {demo_url(args.port, prod.id) for prod in PRODUCTS}
    for product in db.list_products():
        if product.url in urls:
            db.remove_product(product.id)
    if args.clear:
        print("Товари демо-магазину прибрано")
        return 0

    shop = ShopState()
    now = utcnow()
    for prod in PRODUCTS:
        if prod.id not in STORY:
            continue
        current = shop.get(prod.id)
        added = db.add_product(demo_url(args.port, prod.id), prod.name, None, TARGETS.get(prod.id))
        prices = []
        for days_ago, factor in STORY[prod.id]:
            price = (Decimal(prod.price) * factor).quantize(Decimal(1))
            in_stock = current["in_stock"] if days_ago == STORY[prod.id][-1][0] else True
            db.add_history(added.id, price, "UAH", in_stock, now - timedelta(days=days_ago, hours=prod.id))
            prices.append(price)
        # останній стан збігається з тим, що зараз показує демо-магазин, тож зайвого сповіщення не буде
        last = Decimal(current["price"])
        if last != prices[-1]:
            db.add_history(added.id, last, "UAH", current["in_stock"], now - timedelta(hours=1))
        db.save_success(added.id, title=prod.name, price=last, currency="UAH",
                        in_stock=current["in_stock"], lowest=min(prices + [last]), changed=False,
                        when=now - timedelta(minutes=5))
        print(f"№{added.id} {prod.name}")
    print("Готово: /list і /history у боті покажуть демо-історію. Мишку (№1) додайте посиланням на відео.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
