import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.helpers import TOKEN, FakeTelegram  # helpers першими: налаштовують NO_PROXY

from monitor.fetcher import FetchError, Fetcher, validate_url
from monitor.telegram import TelegramClient, TelegramError


class TelegramClientTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeTelegram()
        self.client = TelegramClient(TOKEN, self.api.url)

    def tearDown(self):
        self.api.close()

    def test_send_uses_html_without_preview(self):
        self.assertTrue(self.client.send(5, "<b>Привіт</b>"))
        (msg,) = self.api.sent
        self.assertEqual((msg["chat_id"], msg["text"], msg["parse_mode"]), (5, "<b>Привіт</b>", "HTML"))
        self.assertTrue(msg["link_preview_options"]["is_disabled"])

    def test_waits_and_retries_on_429(self):
        self.api.failures = [(429, {"retry_after": 0})]
        self.assertTrue(self.client.send(5, "текст"))
        self.assertEqual(len(self.api.sent), 1)

    def test_blocked_user_does_not_raise(self):
        self.api.failures = [(403, "Forbidden: bot was blocked by the user")]
        self.assertFalse(self.client.send(5, "текст"))

    def test_bad_markup_falls_back_to_plain_text(self):
        self.api.failures = [(400, "Bad Request: can't parse entities")]
        self.assertTrue(self.client.send(5, '<b>Мишка</b> <a href="http://127.0.0.1:8000/product/1">тут</a>'))
        (msg,) = self.api.sent
        self.assertEqual(msg["text"], "Мишка тут (http://127.0.0.1:8000/product/1)")
        self.assertNotIn("parse_mode", msg)

    def test_wrong_token(self):
        with self.assertRaises(TelegramError):
            TelegramClient("1:wrong", self.api.url).get_me()

    def test_get_updates_offset(self):
        self.api.updates = [{"update_id": 10}, {"update_id": 11}]
        self.assertEqual(len(self.client.get_updates(None, poll_timeout=0)), 2)
        self.assertEqual(self.client.get_updates(11, poll_timeout=0), [{"update_id": 11}])

    def test_no_connection(self):
        client = TelegramClient(TOKEN, "http://127.0.0.1:9", timeout=2)
        with self.assertRaises(TelegramError):
            client.get_me()


class SiteServer:
    """Маленький сайт з довільними відповідями для перевірки завантажувача."""

    def __init__(self, routes: dict[str, tuple[int, bytes, str]]):
        self.hits: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.hits.append(self.path)
                status, body, ctype = routes.get(self.path, (404, b"nope", "text/plain"))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FetcherTest(unittest.TestCase):
    def setUp(self):
        cp1251 = "<p>Ціна 100 грн</p>".encode("cp1251")
        self.site = SiteServer({
            "/robots.txt": (200, b"User-agent: *\nDisallow: /private/\n", "text/plain"),
            "/ok": (200, "<h1>Привіт</h1>".encode(), "text/html; charset=utf-8"),
            "/cp1251": (200, cp1251 * 20, "text/html"),
            "/private/x": (200, b"secret", "text/html"),
            "/broken": (500, b"oops", "text/html"),
        })
        self.fetcher = Fetcher("test-agent", timeout=5)

    def tearDown(self):
        self.site.close()

    def test_get_and_encoding(self):
        self.assertIn("Привіт", self.fetcher.get(f"{self.site.base}/ok"))
        self.assertIn("Ціна 100 грн", self.fetcher.get(f"{self.site.base}/cp1251"))

    def test_robots_txt_respected_and_cached(self):
        with self.assertRaises(FetchError) as ctx:
            self.fetcher.get(f"{self.site.base}/private/x")
        self.assertIn("robots.txt", str(ctx.exception))
        self.fetcher.get(f"{self.site.base}/ok")
        self.assertEqual(self.site.hits.count("/robots.txt"), 1)
        self.assertNotIn("/private/x", self.site.hits)
        free = Fetcher("test-agent", timeout=5, respect_robots=False)
        self.assertEqual(free.get(f"{self.site.base}/private/x"), "secret")

    def test_http_errors_are_readable(self):
        with self.assertRaises(FetchError) as ctx:
            self.fetcher.get(f"{self.site.base}/missing")
        self.assertIn("404", str(ctx.exception))
        quick = Fetcher("test-agent", timeout=5, retries=0)
        with self.assertRaises(FetchError) as ctx:
            quick.get(f"{self.site.base}/broken")
        self.assertIn("500", str(ctx.exception))

    def test_validate_url(self):
        self.assertEqual(validate_url(" https://shop.example/p/1#reviews "), "https://shop.example/p/1")
        for bad in ("shop.example/p/1", "ftp://shop.example/x", "javascript:alert(1)"):
            with self.assertRaises(FetchError):
                validate_url(bad)
        for local in ("http://127.0.0.1:8000/product/1", "http://localhost/x", "http://192.168.1.1/",
                      "http://10.0.0.5/admin"):
            with self.assertRaises(FetchError):
                validate_url(local)
            self.assertTrue(validate_url(local, allow_local=True))


if __name__ == "__main__":
    unittest.main()
