"""SQLite: список товарів, їхній останній стан та історія змін ціни."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    url            TEXT NOT NULL UNIQUE,
    title          TEXT NOT NULL DEFAULT '',
    selector       TEXT,                 -- CSS-селектор ціни, якщо автоматика не впоралась
    target_price   TEXT,                 -- «повідомити, коли ціна ≤ X»
    last_price     TEXT,
    currency       TEXT,
    in_stock       INTEGER,              -- 1 / 0 / NULL (магазин не каже)
    lowest_price   TEXT,
    last_checked   TEXT,
    last_error     TEXT,
    fail_count     INTEGER NOT NULL DEFAULT 0,
    error_alerted  INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    price       TEXT NOT NULL,
    currency    TEXT,
    in_stock    INTEGER,
    checked_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history_product ON history(product_id, checked_at);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _dec(value) -> Decimal | None:
    return Decimal(value) if value not in (None, "") else None


def _bool(value) -> bool | None:
    return None if value is None else bool(value)


def _int_bool(value: bool | None):
    return None if value is None else int(value)


@dataclass(frozen=True)
class Product:
    id: int
    url: str
    title: str
    selector: str | None
    target_price: Decimal | None
    last_price: Decimal | None
    currency: str | None
    in_stock: bool | None
    lowest_price: Decimal | None
    last_checked: datetime | None
    last_error: str | None
    fail_count: int
    error_alerted: bool

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Product":
        return cls(
            id=row["id"], url=row["url"], title=row["title"], selector=row["selector"],
            target_price=_dec(row["target_price"]), last_price=_dec(row["last_price"]),
            currency=row["currency"], in_stock=_bool(row["in_stock"]),
            lowest_price=_dec(row["lowest_price"]),
            last_checked=datetime.fromisoformat(row["last_checked"]) if row["last_checked"] else None,
            last_error=row["last_error"], fail_count=row["fail_count"],
            error_alerted=bool(row["error_alerted"]),
        )


@dataclass(frozen=True)
class HistoryPoint:
    price: Decimal
    currency: str | None
    in_stock: bool | None
    checked_at: datetime


class Database:
    """Кожен виклик відкриває власне з'єднання: монітор і бот працюють у різних потоках."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    # ---------- товари ----------
    def add_product(self, url: str, title: str = "", selector: str | None = None,
                    target_price: Decimal | None = None) -> Product:
        """Додає товар; якщо такий URL уже є — повертає наявний (з оновленою ціллю, якщо задана)."""
        with self._conn() as conn:
            row = conn.execute("SELECT id FROM products WHERE url = ?", (url,)).fetchone()
            if row:
                if target_price is not None:
                    conn.execute("UPDATE products SET target_price = ? WHERE id = ?",
                                 (str(target_price), row["id"]))
                product_id = row["id"]
            else:
                cur = conn.execute(
                    "INSERT INTO products (url, title, selector, target_price, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (url, title, selector, str(target_price) if target_price is not None else None,
                     utcnow().isoformat()))
                product_id = cur.lastrowid
        return self.get_product(product_id)

    def get_product(self, product_id: int) -> Product | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
        return Product.from_row(row) if row else None

    def list_products(self) -> list[Product]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM products ORDER BY id").fetchall()
        return [Product.from_row(r) for r in rows]

    def remove_product(self, product_id: int) -> bool:
        with self._conn() as conn:
            return conn.execute("DELETE FROM products WHERE id = ?", (product_id,)).rowcount > 0

    def set_target(self, product_id: int, target: Decimal | None) -> bool:
        with self._conn() as conn:
            return conn.execute("UPDATE products SET target_price = ? WHERE id = ?",
                                (str(target) if target is not None else None, product_id)).rowcount > 0

    # ---------- результати перевірок ----------
    def save_success(self, product_id: int, *, title: str, price: Decimal, currency: str | None,
                     in_stock: bool | None, lowest: Decimal, changed: bool,
                     when: datetime | None = None) -> None:
        when = (when or utcnow()).isoformat()
        with self._conn() as conn:
            conn.execute(
                "UPDATE products SET title = CASE WHEN ? != '' THEN ? ELSE title END, "
                "last_price = ?, currency = ?, in_stock = ?, lowest_price = ?, last_checked = ?, "
                "last_error = NULL, fail_count = 0, error_alerted = 0 WHERE id = ?",
                (title, title, str(price), currency, _int_bool(in_stock), str(lowest), when, product_id))
            if changed:  # в історію пишемо лише зміни, щоб база не росла від однакових записів
                conn.execute(
                    "INSERT INTO history (product_id, price, currency, in_stock, checked_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (product_id, str(price), currency, _int_bool(in_stock), when))

    def save_failure(self, product_id: int, error: str, alerted: bool) -> None:
        with self._conn() as conn:
            conn.execute(
                "UPDATE products SET last_error = ?, fail_count = fail_count + 1, last_checked = ?, "
                "error_alerted = MAX(error_alerted, ?) WHERE id = ?",
                (error[:300], utcnow().isoformat(), int(alerted), product_id))

    def add_history(self, product_id: int, price: Decimal, currency: str | None,
                    in_stock: bool | None, when: datetime) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO history (product_id, price, currency, in_stock, checked_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (product_id, str(price), currency, _int_bool(in_stock), when.isoformat()))

    def history(self, product_id: int, limit: int = 10) -> list[HistoryPoint]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM history WHERE product_id = ? ORDER BY checked_at DESC, id DESC LIMIT ?",
                (product_id, limit)).fetchall()
        return [HistoryPoint(Decimal(r["price"]), r["currency"], _bool(r["in_stock"]),
                             datetime.fromisoformat(r["checked_at"])) for r in rows]
