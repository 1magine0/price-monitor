"""Налаштування монітора з файлу .env (або змінних оточення)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:  # python-dotenv потрібен лише для читання .env; у Docker змінні передаються напряму
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; price-monitor/1.0)"


class ConfigError(ValueError):
    """Помилка в .env — повідомлення пояснює, що саме виправити."""


@dataclass(frozen=True)
class Settings:
    bot_token: str
    chat_ids: frozenset[int]       # хто отримує сповіщення і може керувати списком
    check_interval_sec: int
    min_drop_percent: Decimal       # сповіщати лише про падіння від N %
    notify_on_rise: bool
    notify_stock: bool              # «знову в наявності» / «закінчився»
    error_alert_after: int          # після скількох помилок поспіль попередити
    request_delay_sec: float        # пауза між запитами, щоб не навантажувати сайт
    request_timeout_sec: float
    respect_robots: bool
    allow_local_urls: bool
    user_agent: str
    db_path: Path
    demo_mode: bool
    tz: ZoneInfo = ZoneInfo("UTC")
    telegram_api_url: str = "https://api.telegram.org"

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.bot_token)


# ---------- розбір окремих значень (покрито тестами) ----------

def parse_bool(name: str, value: str) -> bool:
    low = value.strip().lower()
    if low in ("1", "true", "yes", "on", "так"):
        return True
    if low in ("0", "false", "no", "off", "ні", ""):
        return False
    raise ConfigError(f"{name}: очікується 1 або 0, а не «{value}»")


def parse_int(name: str, value: str, minimum: int = 0) -> int:
    try:
        number = int(value.strip())
    except ValueError:
        raise ConfigError(f"{name}: очікується ціле число, а не «{value}»") from None
    if number < minimum:
        raise ConfigError(f"{name}: значення має бути не менше {minimum}")
    return number


def parse_number(name: str, value: str) -> Decimal:
    try:
        number = Decimal(value.strip().replace(",", "."))
    except InvalidOperation:
        raise ConfigError(f"{name}: очікується число, а не «{value}»") from None
    if number < 0:
        raise ConfigError(f"{name}: значення не може бути від'ємним")
    return number


def parse_ids(value: str) -> frozenset[int]:
    ids = set()
    for chunk in value.replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            ids.add(int(chunk))
        except ValueError:
            raise ConfigError(f"CHAT_IDS: «{chunk}» не схоже на Telegram ID (має бути число)") from None
    return frozenset(ids)


def load_settings(env_file: str | Path | None = ".env", environ: dict | None = None) -> Settings:
    if environ is None:
        if load_dotenv and env_file and Path(env_file).exists():
            load_dotenv(env_file, override=False)
        environ = os.environ

    def get(name: str, default: str = "") -> str:
        return str(environ.get(name, default)).strip()

    token = get("BOT_TOKEN")
    if token and (":" not in token or "ваш-токен" in token):
        raise ConfigError("BOT_TOKEN: схоже, це не токен від @BotFather (формат 1234567890:AAH…)")

    demo = parse_bool("DEMO_MODE", get("DEMO_MODE", "0"))
    if demo:
        interval = parse_int("DEMO_CHECK_INTERVAL_SEC", get("DEMO_CHECK_INTERVAL_SEC", "10"), minimum=3)
    else:
        interval = parse_int("CHECK_INTERVAL_MIN", get("CHECK_INTERVAL_MIN", "30"), minimum=1) * 60

    try:
        tz = ZoneInfo(get("TIMEZONE", "Europe/Kyiv"))
    except (ZoneInfoNotFoundError, ValueError):
        raise ConfigError(f"TIMEZONE: невідомий часовий пояс «{get('TIMEZONE')}», приклад: Europe/Kyiv") from None

    return Settings(
        bot_token=token,
        chat_ids=parse_ids(get("CHAT_IDS")),
        check_interval_sec=interval,
        min_drop_percent=parse_number("MIN_DROP_PERCENT", get("MIN_DROP_PERCENT", "0")),
        notify_on_rise=parse_bool("NOTIFY_ON_RISE", get("NOTIFY_ON_RISE", "0")),
        notify_stock=parse_bool("NOTIFY_STOCK", get("NOTIFY_STOCK", "1")),
        error_alert_after=parse_int("ERROR_ALERT_AFTER", get("ERROR_ALERT_AFTER", "3"), minimum=1),
        request_delay_sec=float(parse_number("REQUEST_DELAY_SEC", get("REQUEST_DELAY_SEC", "2"))),
        request_timeout_sec=float(parse_number("REQUEST_TIMEOUT_SEC", get("REQUEST_TIMEOUT_SEC", "20"))),
        respect_robots=parse_bool("RESPECT_ROBOTS", get("RESPECT_ROBOTS", "1")),
        # демо-магазин працює на 127.0.0.1, тож у демо-режимі локальні адреси дозволені
        allow_local_urls=demo or parse_bool("ALLOW_LOCAL_URLS", get("ALLOW_LOCAL_URLS", "0")),
        user_agent=get("USER_AGENT") or DEFAULT_USER_AGENT,
        db_path=Path(get("DB_PATH", "data/monitor.sqlite3")),
        demo_mode=demo,
        tz=tz,
        telegram_api_url=(get("TELEGRAM_API_URL") or "https://api.telegram.org").rstrip("/"),
    )
