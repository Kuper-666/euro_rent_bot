import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from geo_filter import filter_european, is_european_listing, rejection_reason


class TestNonEuropeanRejected(unittest.TestCase):
    """Города, которые реально мелькали в @ExpatRent_Community."""

    def test_observed_leaks(self):
        cases = [
            ("Apartment for rent in Brazzaville", "2 bedroom flat, 300000 XAF"),
            ("Studio in Mauritius", "Furnished studio near the beach"),
            ("Appartement à louer Rabat", "Location longue durée, 5000 MAD"),
            ("Flat for rent Douala Cameroon", "3 bedrooms, bills included"),
            ("House for rent Peninsula, OH", "4 bed house, $1,800/month"),
            ("Appartement Agadir", "Location meublée, 450 € par mois"),
            ("Studio Alger, Algeria", "Location appartement 400 EUR"),
        ]
        for title, summary in cases:
            with self.subTest(title=title):
                self.assertFalse(is_european_listing(title, summary))

    def test_euro_price_does_not_override_blocklist(self):
        # Марокканские объявления часто с ценой в евро.
        self.assertFalse(
            is_european_listing("Location Rabat Agdal", "800 €/mois, meublé")
        )

    def test_us_state_code(self):
        self.assertFalse(is_european_listing("Condo in Austin, TX", "2 bed"))
        self.assertEqual(
            rejection_reason("House in Peninsula, OH", "4 bed"), "us state code"
        )

    def test_non_european_domain(self):
        self.assertFalse(
            is_european_listing(
                "Nice flat for rent", "2 rooms", "https://example.ma/flat/1"
            )
        )

    def test_non_european_currency(self):
        self.assertFalse(is_european_listing("Flat for rent", "1200 USD/month"))

    def test_no_signal_rejected(self):
        self.assertFalse(
            is_european_listing("Lovely apartment", "2 rooms, available now")
        )


class TestEuropeanAccepted(unittest.TestCase):
    def test_cities(self):
        cases = [
            ("Wohnung in Berlin zu vermieten", "2 Zimmer, 950 € warm"),
            ("Аренда квартиры в Таллине", "2 комнаты, 640 евро"),
            ("Piso en alquiler en Barcelona", "3 habitaciones"),
            ("Byt k pronájmu Praha", "2+kk, 25000 Kč"),
            ("Flat to rent in Scarborough", "2 bed, £750 pcm"),
            ("Studio in Minusio TI", "1.5 locali, CHF 900"),
        ]
        for title, summary in cases:
            with self.subTest(title=title):
                self.assertTrue(is_european_listing(title, summary))

    def test_european_portal_domain(self):
        self.assertTrue(
            is_european_listing(
                "2-Zimmer-Wohnung", "ab sofort frei",
                "https://www.immobilienscout24.de/expose/123",
            )
        )
        self.assertTrue(
            is_european_listing(
                "Mieszkanie do wynajęcia", "2 pokoje",
                "https://www.otodom.pl/pl/oferta/abc",
            )
        )

    def test_european_tld(self):
        self.assertTrue(
            is_european_listing(
                "Korter üürile anda", "2 tuba", "https://www.kv.ee/123"
            )
        )

    def test_euro_currency_signal(self):
        self.assertTrue(
            is_european_listing("Furnished studio", "650 €/month, bills included")
        )


class TestFilterEuropean(unittest.TestCase):
    def test_filter(self):
        entries = [
            {"title": "Flat in Berlin", "summary": "900 €", "url": ""},
            {"title": "Flat in Douala", "summary": "bills included", "url": ""},
            {"title": "Piso en Madrid", "summary": "alquiler", "url": ""},
            {"title": "Lovely home", "summary": "available", "url": ""},
        ]
        result = filter_european(entries)
        self.assertEqual([e["title"] for e in result],
                         ["Flat in Berlin", "Piso en Madrid"])


if __name__ == "__main__":
    unittest.main()
