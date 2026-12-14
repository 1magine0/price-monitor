import unittest
from decimal import Decimal as D

from monitor.config import ConfigError, load_settings
from monitor.detector import Alert
from monitor.telegram import plain_text
from monitor.texts import alert_text, format_money, format_percent, interval_text, plural

NB = " "


class MoneyTest(unittest.TestCase):
    def test_format_money(self):
        self.assertEqual(format_money(D(1999), "UAH"), f"1{NB}999{NB}₴")
        self.assertEqual(format_money(D("1299.5"), "UAH"), f"1{NB}299,50{NB}₴")
        self.assertEqual(format_money(D("1299.99"), "USD"), "$1,299.99")
        self.assertEqual(format_money(D("51.77"), "GBP"), "£51.77")
        self.assertEqual(format_money(D(15), "EUR"), f"15{NB}€")
        self.assertEqual(format_money(D(15), None), "15")
        self.assertEqual(format_money(None, "UAH"), "—")

    def test_percent_and_plural(self):
        self.assertEqual(format_percent(D("20.0")), "20%")
        self.assertEqual(format_percent(D("2.5")), "2,5%")
        self.assertEqual([plural(n, "товар", "товари", "товарів") for n in (1, 3, 5, 11, 21, 22)],
                         ["товар", "товари", "товарів", "товарів", "товар", "товари"])
        self.assertEqual(interval_text(10), "кожні 10 с")
        self.assertEqual(interval_text(1800), "кожні 30 хв")
        self.assertEqual(interval_text(3600), "щогодини")


class AlertTextTest(unittest.TestCase):
    def test_drop_message(self):
        alert = Alert("drop", 1, "Мишка <Pro> & Co", "https://shop.example/p?a=1&b=2", "UAH",
                      D(2499), D(1999), D("20.0"), lowest_ever=True, target_reached=True,
                      target_price=D(2000), in_stock=True)
        text = alert_text(alert)
        self.assertIn("Ціна знизилась на 20%", text)
        self.assertIn(f"<s>2{NB}499{NB}₴</s> → <b>1{NB}999{NB}₴</b>", text)
        self.assertIn(f"−500{NB}₴", text)
        self.assertIn("Найнижча ціна", text)
        self.assertIn("ціль досягнута", text)
        self.assertIn("Мишка &lt;Pro&gt; &amp; Co", text)          # назва з сайту екранована
        self.assertIn('href="https://shop.example/p?a=1&amp;b=2"', text)
        self.assertIn("shop.example", text)

    def test_other_kinds(self):
        base = dict(product_id=1, title="Навушники", url="https://s.example/3", currency="UAH")
        self.assertIn("Знову в наявності", alert_text(Alert("back_in_stock", **base, new_price=D(2199))))
        self.assertIn("закінчився", alert_text(Alert("out_of_stock", **base, new_price=D(2199))))
        self.assertIn("Не вдається перевірити", alert_text(Alert("error", **base, error="404")))
        self.assertIn("знову працює", alert_text(Alert("recovered", **base, new_price=D(1))))
        self.assertIn("зросла", alert_text(Alert("rise", **base, old_price=D(1), new_price=D(2),
                                                  percent=D(100))))

    def test_plain_text_for_console(self):
        self.assertEqual(plain_text('<b>Ціна</b> <a href="https://x.example/?a=1&amp;b=2">Мишка</a> &lt;3'),
                         "Ціна Мишка (https://x.example/?a=1&b=2) <3")


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        s = load_settings(environ={"BOT_TOKEN": "123:abc", "CHAT_IDS": "1, 2"})
        self.assertEqual(s.chat_ids, frozenset({1, 2}))
        self.assertEqual(s.check_interval_sec, 1800)
        self.assertFalse(s.allow_local_urls)
        self.assertTrue(s.respect_robots)
        self.assertEqual(s.tz.key, "Europe/Kyiv")

    def test_demo_mode(self):
        s = load_settings(environ={"DEMO_MODE": "1", "DEMO_CHECK_INTERVAL_SEC": "7"})
        self.assertEqual(s.check_interval_sec, 7)
        self.assertTrue(s.allow_local_urls)       # демо-магазин живе на 127.0.0.1
        self.assertFalse(s.telegram_enabled)

    def test_errors_are_explained(self):
        cases = [{"BOT_TOKEN": "1234567890:AAAA-ваш-токен"}, {"CHAT_IDS": "@me"},
                 {"CHECK_INTERVAL_MIN": "0"}, {"MIN_DROP_PERCENT": "п'ять"},
                 {"NOTIFY_ON_RISE": "maybe"}, {"TIMEZONE": "Kyiv"}]
        for env in cases:
            with self.assertRaises(ConfigError, msg=env):
                load_settings(environ=env)


if __name__ == "__main__":
    unittest.main()
