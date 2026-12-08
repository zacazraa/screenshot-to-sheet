import unittest
from pathlib import Path

from slipbot.book_codes import book_from_text, normalize_prefix, resolve_book
from slipbot.models import SheetWager
from slipbot.parser import _apply_printed_book

OCR_FIXTURES = Path(__file__).parent / "fixtures" / "book_ocr"


class BookCodeTests(unittest.TestCase):
    def test_prefixed_book(self):
        self.assertEqual(resolve_book("qrs", "Caesars"), "QRS-CZR")

    def test_no_prefix_is_blank(self):
        self.assertIsNone(resolve_book(None, "FD"))

    def test_unknown_book_is_blank(self):
        self.assertIsNone(resolve_book("QRS", "mystery"))

    def test_offshore_and_exchange_need_no_prefix(self):
        self.assertEqual(resolve_book(None, "Bookmaker"), "OS - BookMaker")

    def test_prefix_validation(self):
        self.assertEqual(normalize_prefix("v-to"), "VTO")
        with self.assertRaises(ValueError):
            normalize_prefix("x")


class PrintedBookTests(unittest.TestCase):
    def test_every_saved_receipt_names_its_own_book(self):
        """Receipt text in each book's wording (named <code>_<n>.txt) maps to that book only."""
        fixtures = sorted(OCR_FIXTURES.glob("*.txt"))
        self.assertTrue(fixtures)
        for path in fixtures:
            with self.subTest(path=path.name):
                expected = path.stem.split("_")[0].upper()
                self.assertEqual(book_from_text([path.read_text()]), expected)

    def test_a_mixed_upload_or_no_signature_leaves_the_model_reading(self):
        mgm = (OCR_FIXTURES / "mgm_1.txt").read_text()
        czr = (OCR_FIXTURES / "czr_1.txt").read_text()
        self.assertIsNone(book_from_text(["Wager $100  Odds +150  Over 6.5"]))
        self.assertIsNone(book_from_text([mgm, czr]))
        self.assertEqual(book_from_text([mgm, "Wager $100"]), "MGM")

    def test_printed_book_overrides_the_model_and_clears_the_missing_note(self):
        wager = SheetWager(event_date=None, book=None, selection="ml heat", stake=10, odds=100,
                           source_book_code="CZR", book_name="Caesars (CZR)",
                           notes={"book": "sportsbook not identified"})
        _apply_printed_book([wager], "MGM")
        self.assertEqual(wager.source_book_code, "MGM")
        self.assertEqual(wager.book_name, "BetMGM (MGM)")
        self.assertNotIn("book", wager.notes)


if __name__ == "__main__":
    unittest.main()
