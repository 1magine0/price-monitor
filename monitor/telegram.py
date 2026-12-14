"""Мінімальний клієнт Telegram Bot API на requests: надсилання повідомлень і отримання команд."""

from __future__ import annotations

import logging
import re
import time
from html import unescape

import requests

log = logging.getLogger(__name__)


class TelegramError(RuntimeError):
    pass


def plain_text(html: str) -> str:
    """HTML-повідомлення → простий текст: посилання стають «назва (адреса)»."""
    html = re.sub(r'<a href="([^"]*)">(.*?)</a>', r"\2 (\1)", html)
    return unescape(re.sub(r"<[^>]+>", "", html))


class TelegramClient:
    def __init__(self, token: str, api_url: str = "https://api.telegram.org", timeout: float = 15):
        if not token:
            raise TelegramError("Не задано BOT_TOKEN")
        self.base = f"{api_url.rstrip('/')}/bot{token}"
        self.timeout = timeout
        self.session = requests.Session()

    def call(self, method: str, params: dict | None = None, http_timeout: float | None = None):
        """Виклик методу API. 429 (забагато повідомлень) — чекаємо, скільки просить Telegram, і повторюємо."""
        for attempt in range(3):
            try:
                resp = self.session.post(f"{self.base}/{method}", json=params or {},
                                         timeout=http_timeout or self.timeout)
                data = resp.json()
            except requests.RequestException as exc:
                raise TelegramError(f"Немає зв'язку з Telegram: {exc.__class__.__name__}") from None
            except ValueError:
                raise TelegramError(f"Telegram повернув не JSON (HTTP {resp.status_code})") from None
            if data.get("ok"):
                return data.get("result")
            if data.get("error_code") == 429 and attempt < 2:
                wait = int(data.get("parameters", {}).get("retry_after", 1))
                log.warning("Telegram просить зачекати %s с", wait)
                time.sleep(min(wait, 60))
                continue
            raise TelegramError(f"{method}: {data.get('error_code')} {data.get('description')}")
        raise TelegramError(f"{method}: Telegram не прийняв запит після повторів")

    def get_me(self) -> dict:
        return self.call("getMe")

    def send(self, chat_id: int, text: str, preview: bool = False) -> bool:
        """Надсилає повідомлення. Якщо користувач заблокував бота — не падаємо, а повертаємо False."""
        try:
            self.call("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                                      "link_preview_options": {"is_disabled": not preview}})
            return True
        except TelegramError as exc:
            if " 400 " not in str(exc):
                log.error("Не вдалося надіслати повідомлення в чат %s: %s", chat_id, exc)
                return False
            # Telegram не прийняв розмітку (наприклад, посилання на локальну адресу) —
            # надсилаємо той самий текст без форматування, щоб сповіщення не загубилось
            log.warning("Telegram не прийняв розмітку (%s), надсилаю простим текстом", exc)
        try:
            self.call("sendMessage", {"chat_id": chat_id, "text": plain_text(text),
                                      "link_preview_options": {"is_disabled": True}})
            return True
        except TelegramError as exc:
            log.error("Не вдалося надіслати повідомлення в чат %s: %s", chat_id, exc)
            return False

    def get_updates(self, offset: int | None, poll_timeout: int = 25) -> list[dict]:
        params = {"timeout": poll_timeout, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        return self.call("getUpdates", params, http_timeout=poll_timeout + 10) or []

    def set_commands(self, commands: list[tuple[str, str]]) -> None:
        self.call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]})
