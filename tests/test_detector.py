import unittest
from decimal import Decimal as D

from monitor.db import Product
from monitor.detector import Rules, detect, detect_failure, percent_change
from monitor.prices import Price, ProductInfo


def product(last=None, lowest=None, in_stock=True, target=None, currency="UAH",
            fail_count=0, error_alerted=False) -> Product:
    return Product(id=7, url="https://shop.example/p/7", title="Мишка", selector=None,
                   target_price=D(target) if target is not None else None,
                   last_price=D(last) if last is not None else None, currency=currency,
                   in_stock=in_stock, lowest_price=D(lowest) if lowest is not None else None,
                   last_checked=None, last_error=None, fail_count=fail_count, error_alerted=error_alerted)


def seen(price, in_stock=True, currency="UAH") -> ProductInfo:
    return ProductInfo("Мишка", Price(D(price), currency), in_stock, "json-ld")


class DetectTest(unittest.TestCase):
    rules = Rules()

    def kinds(self, result):
        return [a.kind for a in result.alerts]

    def test_first_check_is_baseline_without_alerts(self):
        result = detect(product(last=None), seen(1999), self.rules)
        self.assertEqual(result.alerts, [])
        self.assertTrue(result.changed)
        self.assertEqual(result.lowest, D(1999))

    def test_same_price_no_alert_no_history(self):
        result = detect(product(last=1999, lowest=1999), seen(1999), self.rules)
        self.assertEqual(result.alerts, [])
        self.assertFalse(result.changed)

    def test_price_drop(self):
        result = detect(product(last=2499, lowest=2299), seen(1999), self.rules)
        (alert,) = result.alerts
        self.assertEqual((alert.kind, alert.old_price, alert.new_price, alert.percent, alert.difference),
                         ("drop", D(2499), D(1999), D("20.0"), D(500)))
        self.assertTrue(alert.lowest_ever)
        self.assertEqual(result.lowest, D(1999))
        self.assertTrue(result.changed)

    def test_drop_but_not_lowest_ever(self):
        result = detect(product(last=2499, lowest=1899), seen(1999), self.rules)
        self.assertFalse(result.alerts[0].lowest_ever)
        self.assertEqual(result.lowest, D(1899))

    def test_small_drop_below_threshold_is_ignored(self):
        rules = Rules(min_drop_percent=D(5))
        result = detect(product(last=2000, lowest=2000), seen(1950), rules)  # −2,5 %
        self.assertEqual(result.alerts, [])
        self.assertTrue(result.changed)  # в історію все одно пишемо

    def test_target_reached_even_below_threshold(self):
        rules = Rules(min_drop_percent=D(10))
        result = detect(product(last=2050, lowest=2050, target=2000), seen(1990), rules)
        (alert,) = result.alerts
        self.assertTrue(alert.target_reached)
        self.assertEqual(alert.target_price, D(2000))

    def test_target_not_repeated_when_already_below(self):
        result = detect(product(last=1990, lowest=1990, target=2000), seen(1950), self.rules)
        self.assertFalse(result.alerts[0].target_reached)

    def test_rise_only_when_enabled(self):
        self.assertEqual(detect(product(last=1999, lowest=1999), seen(2199), self.rules).alerts, [])
        result = detect(product(last=1999, lowest=1999), seen(2199), Rules(notify_on_rise=True))
        self.assertEqual(self.kinds(result), ["rise"])
        self.assertEqual(result.alerts[0].percent, D("10.0"))

    def test_back_in_stock_and_out_of_stock(self):
        back = detect(product(last=2199, lowest=2199, in_stock=False), seen(2199, True), self.rules)
        self.assertEqual(self.kinds(back), ["back_in_stock"])
        gone = detect(product(last=2199, lowest=2199, in_stock=True), seen(2199, False), self.rules)
        self.assertEqual(self.kinds(gone), ["out_of_stock"])
        quiet = detect(product(last=2199, in_stock=False), seen(2199, True), Rules(notify_stock=False))
        self.assertEqual(quiet.alerts, [])
        unknown = detect(product(last=2199, in_stock=None), seen(2199, True), self.rules)
        self.assertEqual(unknown.alerts, [])

    def test_drop_and_back_in_stock_together(self):
        result = detect(product(last=2199, lowest=2199, in_stock=False), seen(1899, True), self.rules)
        self.assertEqual(self.kinds(result), ["drop", "back_in_stock"])

    def test_currency_change_resets_baseline(self):
        result = detect(product(last=2499, lowest=2499, currency="UAH"), seen(60, currency="USD"), self.rules)
        self.assertEqual(result.alerts, [])
        self.assertEqual(result.lowest, D(60))

    def test_recovered_after_error_alert(self):
        result = detect(product(last=1999, lowest=1999, error_alerted=True), seen(1999), self.rules)
        self.assertEqual(self.kinds(result), ["recovered"])

    def test_error_alert_once_after_n_failures(self):
        rules = Rules(error_alert_after=3)
        self.assertIsNone(detect_failure(product(last=1, fail_count=0), "404", rules))
        self.assertIsNone(detect_failure(product(last=1, fail_count=1), "404", rules))
        alert = detect_failure(product(last=1, fail_count=2), "404", rules)
        self.assertEqual((alert.kind, alert.error), ("error", "404"))
        self.assertIsNone(detect_failure(product(last=1, fail_count=5, error_alerted=True), "404", rules))

    def test_percent_change(self):
        self.assertEqual(percent_change(D(3), D(2)), D("33.3"))
        self.assertEqual(percent_change(D(0), D(5)), D(0))


if __name__ == "__main__":
    unittest.main()
