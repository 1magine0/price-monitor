"""Демо-магазин для відео і тестів: локальний сайт з товарами, ціни яких можна змінити командою.

    python -m monitor.demo_shop                    # запустити на http://127.0.0.1:8000
    python -m monitor.demo_shop drop 1 --percent 20  # знизити ціну товару №1 на 20 %
    python -m monitor.demo_shop set 1 1999         # встановити ціну
    python -m monitor.demo_shop stock 3 on         # товар №3 з'явився в наявності
    python -m monitor.demo_shop reset              # повернути початкові ціни
    python -m monitor.demo_shop show               # поточні ціни

Товари і ціни вигадані. Сторінки мають таку саму розмітку schema.org/Product, як справжні магазини,
тож монітор читає їх тим самим кодом. Ціни зберігаються у файлі, тому команди з іншого терміналу
одразу видно на сайті.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

SHOP_NAME = "Піксель"
DEFAULT_STATE = Path("data/demo_shop.json")


@dataclass(frozen=True)
class DemoProduct:
    id: int
    name: str
    description: str
    price: int
    in_stock: bool
    icon: str
    color: str


PRODUCTS = (
    DemoProduct(1, "Ігрова мишка Nimbus X1 Wireless", "Бездротова, 58 г, сенсор 26 000 DPI, до 80 годин роботи.",
                2499, True, "🖱️", "#6366f1"),
    DemoProduct(2, "Механічна клавіатура Kestrel TKL", "Без цифрового блоку, лінійні перемикачі, гаряча заміна.",
                3999, True, "⌨️", "#0ea5e9"),
    DemoProduct(3, "Навушники Echo Pro 7.1", "Об'ємний звук 7.1, знімний мікрофон, вага 290 г.",
                2199, False, "🎧", "#f59e0b"),
    DemoProduct(4, "Килимок Glide XL Control", "900 × 400 мм, контрольна поверхня, прошиті краї.",
                899, True, "🟪", "#10b981"),
)
BY_ID = {p.id: p for p in PRODUCTS}


# --------------------------------------------------------------------------- #
# Стан цін (файл JSON)
# --------------------------------------------------------------------------- #
class ShopState:
    def __init__(self, path: str | Path = DEFAULT_STATE):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _defaults(self) -> dict:
        return {str(p.id): {"price": p.price, "in_stock": p.in_stock} for p in PRODUCTS}

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return self._defaults()
        merged = self._defaults()
        for key, value in data.items():
            if key in merged:
                merged[key].update(value)
        return merged

    def save(self, data: dict) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)  # атомарно: сервер ніколи не прочитає напівзаписаний файл

    def get(self, product_id: int) -> dict:
        return self.load()[str(product_id)]

    def set_price(self, product_id: int, price: int) -> None:
        if product_id not in BY_ID:
            raise KeyError(product_id)
        data = self.load()
        data[str(product_id)]["price"] = int(price)
        self.save(data)

    def drop(self, product_id: int, percent: Decimal) -> int:
        current = Decimal(self.get(product_id)["price"])
        new = int((current * (100 - percent) / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        self.set_price(product_id, new)
        return new

    def set_stock(self, product_id: int, in_stock: bool) -> None:
        if product_id not in BY_ID:
            raise KeyError(product_id)
        data = self.load()
        data[str(product_id)]["in_stock"] = bool(in_stock)
        self.save(data)

    def reset(self) -> None:
        self.save(self._defaults())


# --------------------------------------------------------------------------- #
# Сторінки
# --------------------------------------------------------------------------- #
CSS = """
*{box-sizing:border-box}body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;
background:#0f172a;color:#e2e8f0}a{color:inherit;text-decoration:none}
header{padding:18px 32px;background:#111827;border-bottom:1px solid #1f2937;display:flex;gap:12px;align-items:center}
header b{font-size:22px}header span{color:#94a3b8;font-size:14px}
main{max-width:980px;margin:0 auto;padding:28px 24px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:18px}
.card{background:#111827;border:1px solid #1f2937;border-radius:16px;padding:18px}
.pic{height:150px;border-radius:12px;display:flex;align-items:center;justify-content:center;font-size:64px}
.big .pic{height:300px;font-size:120px}
.name{margin:14px 0 6px;font-size:16px;line-height:1.3}
.price{font-size:26px;font-weight:700;color:#4ade80}.old{color:#94a3b8;text-decoration:line-through;margin-left:8px;font-size:16px}
.badge{display:inline-block;background:#dc2626;color:white;border-radius:8px;padding:2px 8px;font-size:14px;margin-left:8px}
.stock{font-size:14px;margin-top:8px}.in{color:#4ade80}.out{color:#f87171}
.big{display:grid;grid-template-columns:1fr 1fr;gap:28px}.big h1{font-size:28px;margin:0 0 12px}
.desc{color:#cbd5e1;line-height:1.5}.btn{margin-top:18px;display:inline-block;padding:12px 22px;border-radius:12px;
background:#2563eb;font-weight:600}.btn.off{background:#374151;color:#9ca3af}
footer{color:#64748b;font-size:13px;text-align:center;padding:24px}
"""


def money(value: int) -> str:
    return f"{value:,}".replace(",", " ") + " ₴"


def _price_html(product: DemoProduct, state: dict) -> str:
    price = state["price"]
    html = f'<span class="price">{money(price)}</span>'
    if price < product.price:
        pct = round((product.price - price) / product.price * 100)
        html += f'<span class="old">{money(product.price)}</span><span class="badge">−{pct}%</span>'
    return html


def _stock_html(state: dict) -> str:
    return ('<div class="stock in">● В наявності</div>' if state["in_stock"]
            else '<div class="stock out">● Немає в наявності</div>')


def _layout(title: str, body: str, refresh: int | None = None, head: str = "") -> str:
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return (f'<!doctype html><html lang="uk"><head><meta charset="utf-8">{meta}'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{escape(title)}</title>{head}<style>{CSS}</style></head><body>'
            f'<header><b>🎮 {SHOP_NAME}</b><span>демо-магазин ігрової периферії</span></header>'
            f'<main>{body}</main><footer>Демо-сайт для показу монітора цін. Товари й ціни вигадані.</footer>'
            f'</body></html>')


def _pic(product: DemoProduct) -> str:
    return (f'<div class="pic" style="background:linear-gradient(135deg,{product.color},#1e293b)">'
            f'{product.icon}</div>')


def catalog_page(state: ShopState, refresh: int | None = None) -> str:
    data = state.load()
    cards = "".join(
        f'<a class="card" href="/product/{p.id}">{_pic(p)}<div class="name">{escape(p.name)}</div>'
        f'{_price_html(p, data[str(p.id)])}{_stock_html(data[str(p.id)])}</a>' for p in PRODUCTS)
    return _layout(f"{SHOP_NAME} — каталог", f'<div class="grid">{cards}</div>', refresh)


def product_page(product: DemoProduct, state: ShopState, base_url: str, refresh: int | None = None) -> str:
    current = state.get(product.id)
    url = f"{base_url}/product/{product.id}"
    json_ld = {
        "@context": "https://schema.org", "@type": "Product", "name": product.name,
        "description": product.description, "sku": f"PX-{product.id:04d}",
        "brand": {"@type": "Brand", "name": SHOP_NAME},
        "offers": {"@type": "Offer", "url": url, "priceCurrency": "UAH",
                   "price": f"{current['price']}.00",
                   "availability": "https://schema.org/" + ("InStock" if current["in_stock"] else "OutOfStock")},
    }
    head = (f'<meta property="og:title" content="{escape(product.name)}">'
            f'<script type="application/ld+json">{json.dumps(json_ld, ensure_ascii=False)}</script>')
    button = ('<span class="btn">Купити</span>' if current["in_stock"]
              else '<span class="btn off">Повідомити про наявність</span>')
    body = (f'<p><a href="/">← Каталог</a></p><div class="big">{_pic(product)}<div>'
            f'<h1>{escape(product.name)}</h1>{_price_html(product, current)}{_stock_html(current)}'
            f'<p class="desc">{escape(product.description)}</p>{button}</div></div>')
    return _layout(product.name, body, refresh, head)


def make_handler(state: ShopState):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            parts = urlsplit(self.path)
            query = parse_qs(parts.query)
            refresh = None
            if query.get("refresh", [""])[0].isdigit():
                refresh = max(1, int(query["refresh"][0]))
            base = f"http://{self.headers.get('Host') or '127.0.0.1'}"

            if parts.path == "/robots.txt":
                return self._send(200, "User-agent: *\nAllow: /\n", "text/plain")
            if parts.path in ("/", "/index.html"):
                return self._send(200, catalog_page(state, refresh))
            match = re.fullmatch(r"/product/(\d+)/?", parts.path)
            if match and int(match.group(1)) in BY_ID:
                return self._send(200, product_page(BY_ID[int(match.group(1))], state, base, refresh))
            return self._send(404, _layout("Не знайдено", "<h1>Сторінку не знайдено</h1>"))

        def _send(self, status: int, body: str, content_type: str = "text/html") -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):  # тихіше: без рядка в консолі на кожен запит
            if os.environ.get("DEMO_SHOP_VERBOSE"):
                super().log_message(fmt, *args)

    return Handler


def make_server(state: ShopState, host: str = "127.0.0.1", port: int = 8000) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(state))
    server.daemon_threads = True
    return server


# --------------------------------------------------------------------------- #
# Командний рядок
# --------------------------------------------------------------------------- #
def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m monitor.demo_shop", description="Демо-магазин для монітора цін")
    p.add_argument("--state", default=str(DEFAULT_STATE), help="файл з цінами (data/demo_shop.json)")
    sub = p.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="запустити сайт (за замовчуванням)")
    serve.add_argument("--port", type=int, default=8000)
    drop = sub.add_parser("drop", help="знизити ціну на N %%")
    drop.add_argument("id", type=int)
    drop.add_argument("--percent", type=Decimal, default=Decimal(20))
    setp = sub.add_parser("set", help="встановити ціну")
    setp.add_argument("id", type=int)
    setp.add_argument("price", type=int)
    stock = sub.add_parser("stock", help="наявність: on / off")
    stock.add_argument("id", type=int)
    stock.add_argument("value", choices=["on", "off"])
    sub.add_parser("reset", help="повернути початкові ціни")
    sub.add_parser("show", help="показати поточні ціни")
    args = p.parse_args(argv)
    state = ShopState(args.state)

    try:
        if args.cmd == "drop":
            old = state.get(args.id)["price"]
            new = state.drop(args.id, args.percent)
            print(f"№{args.id} {BY_ID[args.id].name}: {money(old)} → {money(new)}")
        elif args.cmd == "set":
            old = state.get(args.id)["price"]
            state.set_price(args.id, args.price)
            print(f"№{args.id} {BY_ID[args.id].name}: {money(old)} → {money(args.price)}")
        elif args.cmd == "stock":
            state.set_stock(args.id, args.value == "on")
            print(f"№{args.id} {BY_ID[args.id].name}: {'в наявності' if args.value == 'on' else 'немає в наявності'}")
        elif args.cmd == "reset":
            state.reset()
            print("Ціни і наявність повернуто до початкових")
        elif args.cmd == "show":
            for prod in PRODUCTS:
                cur = state.get(prod.id)
                print(f"№{prod.id} {prod.name}: {money(cur['price'])}"
                      f"{'' if cur['in_stock'] else ' (немає в наявності)'}")
        else:
            port = getattr(args, "port", 8000)
            server = make_server(state, port=port)
            print(f"Демо-магазин «{SHOP_NAME}»: http://127.0.0.1:{port}  (Ctrl+C — зупинити)")
            for prod in PRODUCTS:
                print(f"  http://127.0.0.1:{port}/product/{prod.id}  {prod.name}")
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nЗупинено")
    except (KeyError, IndexError):
        print(f"Немає товару з таким номером. Є: {', '.join(str(i) for i in BY_ID)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
