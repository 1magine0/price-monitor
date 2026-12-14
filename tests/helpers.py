"""Спільне для тестів: підставний Telegram API і демо-магазин на випадковому порту."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# запити до 127.0.0.1 не повинні йти через системний проксі
for _name in ("NO_PROXY", "no_proxy"):
    os.environ[_name] = ",".join(filter(None, ["127.0.0.1", "localhost", os.environ.get(_name, "")]))

from monitor.config import Settings  # noqa: E402
from monitor.demo_shop import ShopState, make_server  # noqa: E402

TOKEN = "123456:TEST-TOKEN"
OWNER = 111
STRANGER = 999


class FakeTelegram:
    """Імітує api.telegram.org: запам'ятовує надіслані повідомлення, віддає підготовлені оновлення.

    failures — черга відповідей з помилкою для sendMessage, напр. [(429, {"retry_after": 0})].
    """

    def __init__(self):
        self.sent: list[dict] = []
        self.calls: list[tuple[str, dict]] = []
        self.updates: list[dict] = []
        self.failures: list[tuple[int, dict | str]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                token, method = self.path.strip("/").split("/", 1)
                fake.calls.append((method, body))
                if token != f"bot{TOKEN}":
                    return self._json({"ok": False, "error_code": 401, "description": "Unauthorized"})
                if method == "sendMessage":
                    if fake.failures:
                        code, extra = fake.failures.pop(0)
                        resp = {"ok": False, "error_code": code, "description": str(extra)}
                        if isinstance(extra, dict):
                            resp["parameters"] = extra
                        return self._json(resp)
                    fake.sent.append(body)
                    return self._json({"ok": True, "result": {"message_id": len(fake.sent)}})
                if method == "getUpdates":
                    offset = body.get("offset") or 0
                    result = [u for u in fake.updates if u["update_id"] >= offset]
                    if not result and body.get("timeout"):
                        time.sleep(min(body["timeout"], 0.5))  # як long polling, без холостого циклу
                    return self._json({"ok": True, "result": result})
                if method == "getMe":
                    return self._json({"ok": True, "result": {"id": 1, "username": "price_test_bot"}})
                return self._json({"ok": True, "result": True})

            def _json(self, data):
                raw = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def texts(self, chat_id: int | None = None) -> list[str]:
        return [m["text"] for m in self.sent if chat_id is None or m["chat_id"] == chat_id]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class DemoShop:
    """Демо-магазин у тимчасовій теці на вільному порту."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = ShopState(Path(self.tmp.name) / "shop.json")
        self.server = make_server(self.state, port=0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, product_id: int) -> str:
        return f"{self.base}/product/{product_id}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()


def make_settings(db_path, api_url: str = "http://127.0.0.1:9", **overrides) -> Settings:
    from zoneinfo import ZoneInfo

    values = dict(
        bot_token=TOKEN, chat_ids=frozenset({OWNER}), check_interval_sec=600,
        min_drop_percent=Decimal(0), notify_on_rise=False, notify_stock=True, error_alert_after=3,
        request_delay_sec=0, request_timeout_sec=5, respect_robots=True, allow_local_urls=True,
        user_agent="test-agent", db_path=Path(db_path), demo_mode=False,
        tz=ZoneInfo("Europe/Kyiv"), telegram_api_url=api_url,
    )
    values.update(overrides)
    return Settings(**values)
