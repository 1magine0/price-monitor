"""Повний сценарій: демо-магазин + бот + підставний Telegram, без інтернету і справжнього токена."""

import os
import tempfile
import threading
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

from tests.helpers import OWNER, STRANGER, DemoShop, FakeTelegram, make_settings

from monitor import __main__ as cli
from monitor.bot import Bot
from monitor.checker import Monitor
from monitor.db import Database
from monitor.detector import Rules
from monitor.fetcher import Fetcher
from monitor.telegram import TelegramClient

NB = " "


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.shop = DemoShop()
        self.api = FakeTelegram()
        self.settings = make_settings(Path(self.tmp.name) / "m.sqlite3", self.api.url)
        self.db = Database(self.settings.db_path)
        self.client = TelegramClient(self.settings.bot_token, self.api.url)

        def notify(text):
            for chat_id in self.settings.chat_ids:
                self.client.send(chat_id, text)

        self.monitor = Monitor(self.db, Fetcher("test-agent", timeout=5, retries=0), Rules.from_settings(self.settings),
                               notify, allow_local_urls=True)
        self.bot = Bot(self.settings, self.db, self.monitor, self.client)

    def tearDown(self):
        self.shop.close()
        self.api.close()
        self.tmp.cleanup()

    def say(self, text, chat_id=OWNER) -> str:
        return "\n".join(self.bot.process(chat_id, text))

    # ------------------------------------------------------------------ #
    def test_full_story_add_drop_alert_history(self):
        reply = self.say(f"{self.shop.url(1)} 2100")
        self.assertIn("Додано до відстеження — №1", reply)
        self.assertIn("Ігрова мишка Nimbus X1 Wireless", reply)
        self.assertIn(f"2{NB}499{NB}₴", reply)
        self.assertIn(f"Ціль: ≤ 2{NB}100{NB}₴", reply)

        # ціна не змінилась — сповіщень немає
        self.assertIn("змін немає", self.say("/check"))
        self.assertEqual(self.api.sent, [])

        self.shop.state.drop(1, D(20))                     # 2499 → 1999 на сайті
        summary = self.say("/check")
        self.assertIn("1 зміна", summary)
        (alert,) = self.api.texts(OWNER)
        self.assertIn("Ціна знизилась на 20%", alert)
        self.assertIn(f"<s>2{NB}499{NB}₴</s> → <b>1{NB}999{NB}₴</b>", alert)
        self.assertIn("Ваша ціль досягнута", alert)
        self.assertIn("Найнижча ціна", alert)

        # повторна перевірка тієї ж ціни не дублює сповіщення
        self.say("/check")
        self.assertEqual(len(self.api.sent), 1)

        history = self.say("/history 1")
        self.assertIn(f"1{NB}999{NB}₴  (−500{NB}₴)", history)
        self.assertIn(f"Найнижча: 1{NB}999{NB}₴", history)

        listing = self.say("/list")
        self.assertIn("Відстежую 1 товар", listing)
        self.assertIn(f"ціль ≤ 2{NB}100{NB}₴", listing)

    def test_back_in_stock_alert(self):
        reply = self.say(f"/add {self.shop.url(3)}")
        self.assertIn("немає в наявності", reply)
        self.shop.state.set_stock(3, True)
        self.monitor.run_round()
        self.assertIn("Знову в наявності", self.api.texts(OWNER)[0])

    def test_duplicate_target_remove(self):
        self.say(self.shop.url(2))
        self.assertIn("уже відстежую", self.say(self.shop.url(2) + "#reviews"))
        self.assertEqual(len(self.db.list_products()), 1)
        self.assertIn("стане ≤", self.say("/target 1 3500"))
        self.assertIn("прибрано", self.say("/target 1 off"))
        self.assertIsNone(self.db.get_product(1).target_price)
        self.assertIn("Більше не відстежую", self.say("/remove 1"))
        self.assertIn("порожній", self.say("/list"))
        self.assertIn("немає", self.say("/remove 1"))

    def test_errors_are_explained_and_alerted_once(self):
        self.assertIn("потрібне посилання", self.say("/add ftp://x"))
        self.assertIn("404", self.say(f"{self.shop.base}/product/99"))
        self.assertIn("Не зрозумів", self.say(f"{self.shop.url(1)} дешевше"))

        self.say(self.shop.url(4))
        self.shop.close()                                   # магазин «упав»
        self.shop = DemoShop()                              # для tearDown
        for _ in range(4):
            self.monitor.run_round()
        alerts = self.api.texts(OWNER)
        self.assertEqual(len(alerts), 1)                    # одне попередження, а не чотири
        self.assertIn("Не вдається перевірити", alerts[0])
        self.assertIn("⚠️ остання перевірка", self.say("/list"))

    def test_access_only_for_chat_ids(self):
        self.assertIn("приватний бот", self.say(self.shop.url(1), chat_id=STRANGER))
        self.assertIn(str(STRANGER), self.say("/id", chat_id=STRANGER))
        self.assertEqual(self.db.list_products(), [])
        self.assertIn("Монітор цін", self.say("/start"))
        self.assertIn("Не знаю такої команди", self.say("/foo"))
        self.assertIn("посилання", self.say("привіт"))

    def test_local_urls_blocked_outside_demo(self):
        strict = Monitor(self.db, Fetcher("t", timeout=5, retries=0), Rules(), lambda t: None, allow_local_urls=False)
        bot = Bot(self.settings, self.db, strict, self.client)
        self.assertIn("Локальні", "\n".join(bot.process(OWNER, self.shop.url(1))))

    def test_polling_loop_handles_updates(self):
        self.api.updates = [{"update_id": 1, "message": {"chat": {"id": OWNER}, "text": f"/add {self.shop.url(1)}"}},
                            {"update_id": 2, "message": {"chat": {"id": OWNER}, "text": "/list@price_test_bot"}}]
        stop = threading.Event()
        original = self.client.get_updates

        def once(offset, poll_timeout=25):
            updates = original(offset, poll_timeout=0)
            if offset is not None:  # другий виклик — усе прочитано, зупиняємо цикл
                stop.set()
            return updates if offset is None else []

        with mock.patch.object(self.client, "get_updates", side_effect=once):
            self.bot.run_polling(stop)
        texts = self.api.texts(OWNER)
        self.assertIn("Додано до відстеження", texts[0])
        self.assertIn("Відстежую 1 товар", texts[1])

    def test_cli_once_and_add_without_telegram(self):
        env = {"DB_PATH": str(Path(self.tmp.name) / "cli.sqlite3"), "DEMO_MODE": "1",
               "REQUEST_DELAY_SEC": "0", "BOT_TOKEN": ""}
        with mock.patch.dict(os.environ, env), mock.patch("builtins.print") as out:
            self.assertEqual(cli.main(["--env", "-", "--add", self.shop.url(1)]), 0)
            self.shop.state.set_price(1, 2299)
            self.assertEqual(cli.main(["--env", "-", "--once"]), 0)
        printed = "\n".join(str(c.args[0]) for c in out.call_args_list if c.args)
        self.assertIn("Додано до відстеження", printed)
        self.assertIn("Ціна знизилась на 8%", printed)
        self.assertNotIn("<b>", printed)                    # у консоль — без HTML-тегів


if __name__ == "__main__":
    unittest.main()
