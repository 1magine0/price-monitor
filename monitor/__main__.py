"""Запуск: python -m monitor  (python -m monitor --help — усі режими)."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading

from . import texts
from .bot import COMMANDS, Bot
from .checker import Monitor
from .config import ConfigError, Settings, load_settings
from .db import Database
from .detector import Rules
from .fetcher import FetchError, Fetcher
from .prices import PriceNotFound, parse_price
from .telegram import TelegramClient, TelegramError, plain_text

log = logging.getLogger("monitor")


def console_notify(text: str) -> None:
    print("\n" + plain_text(text) + "\n", flush=True)


def build(settings: Settings, notify=None) -> tuple[Database, Monitor]:
    db = Database(settings.db_path)
    fetcher = Fetcher(settings.user_agent, settings.request_timeout_sec,
                      settings.request_delay_sec, settings.respect_robots)
    monitor = Monitor(db, fetcher, Rules.from_settings(settings), notify or console_notify,
                      settings.allow_local_urls)
    return db, monitor


def _raise_interrupt(*_):
    raise KeyboardInterrupt


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="python -m monitor", description="Монітор цін з сповіщеннями в Telegram")
    p.add_argument("--env", default=".env", help="файл налаштувань (за замовчуванням .env)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="одна перевірка всіх товарів і вихід (для cron)")
    mode.add_argument("--add", metavar="URL", help="додати товар з командного рядка")
    mode.add_argument("--list", action="store_true", help="показати список товарів")
    p.add_argument("--target", help="з --add: повідомити, коли ціна ≤ цієї суми")
    p.add_argument("--selector", help="з --add: CSS-селектор ціни, якщо сайт без розмітки schema.org")
    p.add_argument("--verbose", "-v", action="store_true", help="докладний журнал")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    try:
        settings = load_settings(args.env)
    except ConfigError as exc:
        print(f"Помилка в налаштуваннях: {exc}", file=sys.stderr)
        return 2

    client = TelegramClient(settings.bot_token, settings.telegram_api_url) if settings.telegram_enabled else None

    def notify(text: str) -> None:
        console_notify(text)
        if client:
            for chat_id in settings.chat_ids:
                client.send(chat_id, text)

    db, monitor = build(settings, notify)

    # ---------- разові команди ----------
    if args.list:
        print(plain_text(texts.list_text(db.list_products())))
        return 0
    if args.add:
        try:
            target = parse_price(args.target).amount if args.target else None
            product, already = monitor.add(args.add, target, args.selector)
        except (FetchError, PriceNotFound) as exc:
            print(f"Не вдалося додати: {exc}", file=sys.stderr)
            return 1
        print(plain_text(texts.added_text(product, texts.interval_text(settings.check_interval_sec), already)))
        return 0
    if args.once:
        result = monitor.run_round()
        print(plain_text(texts.check_summary(result.checked, result.alerts, result.errors)))
        return 0 if not result.errors else 1

    # ---------- постійна робота ----------
    stop = threading.Event()
    signal.signal(signal.SIGTERM, _raise_interrupt)  # docker stop / systemctl stop = Ctrl+C

    if not client:
        log.warning("BOT_TOKEN не задано: сповіщення виводитимуться лише сюди, в консоль")
        try:
            monitor.loop(settings.check_interval_sec, stop)
        except KeyboardInterrupt:
            log.info("Зупинено")
        return 0

    try:
        me = client.get_me()
        client.set_commands(COMMANDS)
    except TelegramError as exc:
        print(f"Не вдалося підключитися до Telegram: {exc}\nПеревірте BOT_TOKEN.", file=sys.stderr)
        return 1
    if not settings.chat_ids:
        log.warning("CHAT_IDS порожній: надішліть боту /id, впишіть число в .env і перезапустіть")
    log.info("Бот @%s запущено%s. Ctrl+C — зупинити", me.get("username"),
             " (демо-режим)" if settings.demo_mode else "")

    bot = Bot(settings, db, monitor, client)
    checker = threading.Thread(target=monitor.loop, args=(settings.check_interval_sec, stop),
                               name="checker", daemon=True)
    checker.start()
    try:
        bot.run_polling(stop)
    except KeyboardInterrupt:
        pass
    stop.set()
    checker.join(timeout=5)
    log.info("Зупинено")
    return 0


if __name__ == "__main__":
    sys.exit(main())
