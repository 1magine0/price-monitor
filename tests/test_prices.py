import json
import unittest
from decimal import Decimal

from monitor.prices import PriceNotFound, extract_product, parse_availability, parse_price


def page(head: str = "", body: str = "") -> str:
    return f"<html><head><title>Магазин</title>{head}</head><body>{body}</body></html>"


def json_ld(data) -> str:
    return f'<script type="application/ld+json">{json.dumps(data, ensure_ascii=False)}</script>'


class ParsePriceTest(unittest.TestCase):
    def check(self, text, amount, currency=None):
        price = parse_price(text)
        self.assertEqual(price.amount, Decimal(amount), text)
        self.assertEqual(price.currency, currency, text)

    def test_ukrainian_formats(self):
        self.check("1 299 грн", "1299", "UAH")
        self.check("1 299 ₴", "1299", "UAH")
        self.check("12 345,50 грн", "12345.50", "UAH")
        self.check("Ціна: 999 ₴", "999", "UAH")
        self.check("від 1 499 грн", "1499", "UAH")
        self.check("1 299 UAH", "1299", "UAH")

    def test_european_and_us_formats(self):
        self.check("$1,299.99", "1299.99", "USD")
        self.check("1.299,99 €", "1299.99", "EUR")
        self.check("£51.77", "51.77", "GBP")
        self.check("12,5", "12.5")
        self.check("1.299", "1299")          # одна крапка і три цифри — роздільник тисяч
        self.check("1,299,000", "1299000")
        self.check("1'299.00 PLN", "1299", "PLN")

    def test_two_prices_in_one_block_are_not_glued(self):
        # стара і нова ціна поруч: беремо першу, а не «24991999»
        self.check("2499 1999 грн", "2499", "UAH")

    def test_trailing_zeros_normalized(self):
        self.assertEqual(str(parse_price("2499.00").amount), "2499")
        self.assertEqual(str(parse_price(2499.0, "uah").amount), "2499")
        self.assertEqual(parse_price(2499, "uah").currency, "UAH")

    def test_no_price(self):
        for text in ("", "Немає в наявності", "ціна за запитом"):
            with self.assertRaises(PriceNotFound):
                parse_price(text)


class AvailabilityTest(unittest.TestCase):
    def test_values(self):
        self.assertTrue(parse_availability("https://schema.org/InStock"))
        self.assertTrue(parse_availability("http://schema.org/PreOrder"))
        self.assertFalse(parse_availability("https://schema.org/OutOfStock"))
        self.assertFalse(parse_availability("SoldOut"))
        self.assertFalse(parse_availability("Немає в наявності"))
        self.assertIsNone(parse_availability(None))
        self.assertIsNone(parse_availability("щось незрозуміле"))


class ExtractProductTest(unittest.TestCase):
    def test_json_ld_simple(self):
        html = page(json_ld({"@context": "https://schema.org", "@type": "Product", "name": "Мишка",
                             "offers": {"@type": "Offer", "price": "2499.00", "priceCurrency": "UAH",
                                        "availability": "https://schema.org/InStock"}}))
        info = extract_product(html)
        self.assertEqual((info.title, info.price.amount, info.price.currency, info.in_stock, info.source),
                         ("Мишка", Decimal(2499), "UAH", True, "json-ld"))

    def test_json_ld_graph_offer_list_and_aggregate(self):
        graph = {"@graph": [{"@type": "WebPage", "name": "Сторінка"},
                            {"@type": ["Product"], "name": "Клавіатура",
                             "offers": [{"price": 4100, "priceCurrency": "UAH"},
                                        {"price": "3999", "priceCurrency": "UAH",
                                         "availability": "OutOfStock"}]}]}
        info = extract_product(page(json_ld(graph)))
        self.assertEqual(info.price.amount, Decimal(3999))  # найнижча з пропозицій
        self.assertFalse(info.in_stock)

        aggregate = {"@type": "Product", "name": "Навушники",
                     "offers": {"@type": "AggregateOffer", "lowPrice": "1899", "highPrice": "2500",
                                "priceCurrency": "UAH"}}
        self.assertEqual(extract_product(page(json_ld(aggregate))).price.amount, Decimal(1899))

    def test_broken_json_ld_is_skipped(self):
        html = page('<script type="application/ld+json">{ це не json </script>',
                    '<span itemprop="price" content="150">150 грн</span>')
        info = extract_product(html)
        self.assertEqual((info.price.amount, info.source), (Decimal(150), "microdata"))

    def test_microdata(self):
        html = page(body='<div itemscope itemtype="https://schema.org/Product">'
                         '<h1 itemprop="name">Килимок</h1>'
                         '<span itemprop="price" content="899.00">899 грн</span>'
                         '<meta itemprop="priceCurrency" content="UAH">'
                         '<link itemprop="availability" href="https://schema.org/InStock"></div>')
        info = extract_product(html)
        self.assertEqual((info.title, info.price.amount, info.price.currency, info.in_stock),
                         ("Килимок", Decimal(899), "UAH", True))

    def test_meta_tags(self):
        html = page('<meta property="og:title" content="Мишка">'
                    '<meta property="product:price:amount" content="1999">'
                    '<meta property="product:price:currency" content="UAH">')
        info = extract_product(html)
        self.assertEqual((info.title, info.price.amount, info.price.currency, info.source),
                         ("Мишка", Decimal(1999), "UAH", "meta"))

    def test_css_selector_wins_and_currency_from_text(self):
        html = page(json_ld({"@type": "Product", "name": "X", "offers": {"price": "100"}}),
                    '<h1>Мишка</h1><div class="price-now">1 799 грн</div>')
        info = extract_product(html, selector=".price-now")
        self.assertEqual((info.price.amount, info.price.currency, info.source, info.title),
                         (Decimal(1799), "UAH", "selector", "Мишка"))

    def test_wrong_selector_is_an_error_not_a_guess(self):
        html = page(json_ld({"@type": "Product", "name": "X", "offers": {"price": "100"}}))
        with self.assertRaises(PriceNotFound):
            extract_product(html, selector=".no-such")

    def test_no_price_anywhere(self):
        with self.assertRaises(PriceNotFound) as ctx:
            extract_product(page(body="<h1>Мишка</h1><p>Дзвоніть</p>"))
        self.assertIn("селектор", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
