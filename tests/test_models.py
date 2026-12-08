import unittest
from decimal import Decimal

from pydantic import ValidationError

from slipbot.models import (
    BatchOutcome,
    ParsedBatch,
    ParsedWager,
    SheetWager,
    TargetField,
    describe_wager,
    format_row_list,
    format_unaccounted_rejection,
)


class ModelTests(unittest.TestCase):
    def test_parser_schema_is_strict_response_compatible(self) -> None:
        schema = ParsedBatch.model_json_schema()

        def assert_supported(node: object) -> None:
            if isinstance(node, dict):
                self.assertNotIn("uniqueItems", node)
                self.assertNotIn("pattern", node)
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False)
                for value in node.values():
                    assert_supported(value)
            elif isinstance(node, list):
                for value in node:
                    assert_supported(value)

        assert_supported(schema)

    def test_normalizes_date_and_selection(self):
        wager = ParsedWager(
            event_date="07/29/26",
            selection="  ML   Yankees ",
            stake=Decimal("10"),
            odds=120,
        )
        self.assertEqual(wager.event_date, "7/29/26")
        self.assertEqual(wager.selection, "ml yankees")

    def test_normalizes_parlay_separator_and_case(self):
        wager = ParsedWager(
            selection="  1.5 Marlins | U5.5 Braves/Phillies ",
            stake=10,
            odds=100,
        )
        self.assertEqual(wager.selection, "1.5 marlins, u5.5 braves/phillies")

    def test_normalizes_full_total_words_to_sheet_shorthand(self):
        wager = ParsedWager(
            selection="Under 5.5 White Sox/Yankees | Over 6.5 Orioles/Tigers",
            stake=10,
            odds=100,
        )
        self.assertEqual(
            wager.selection,
            "u5.5 white sox/yankees, o6.5 orioles/tigers",
        )

    def test_removes_positive_line_plus_but_keeps_negative_line(self):
        positive = ParsedWager(
            selection="1.5 Blue Jays",
            stake=10,
            odds=100,
        )
        supplied_plus = ParsedWager(
            selection="+1.5 Blue Jays",
            stake=10,
            odds=100,
        )
        negative = ParsedWager(
            selection="-1.5 Blue Jays",
            stake=10,
            odds=100,
        )
        self.assertEqual(positive.selection, "1.5 blue jays")
        self.assertEqual(supplied_plus.selection, "1.5 blue jays")
        self.assertEqual(negative.selection, "-1.5 blue jays")

    def test_moves_team_first_spreads_to_line_first(self):
        positive = ParsedWager(
            selection="Toronto Blue Jays +1.5",
            stake=10,
            odds=100,
        )
        negative = ParsedWager(
            selection="Minnesota Lynx -12.5",
            stake=10,
            odds=-115,
        )
        parlay = ParsedWager(
            selection="Toronto Blue Jays +1.5, Chicago Cubs -2.5",
            stake=10,
            odds=291,
        )
        self.assertEqual(positive.selection, "1.5 toronto blue jays")
        self.assertEqual(negative.selection, "-12.5 minnesota lynx")
        self.assertEqual(
            parlay.selection,
            "1.5 toronto blue jays, -2.5 chicago cubs",
        )

    def test_keeps_period_before_spread_line(self):
        wager = ParsedWager(
            selection="1H Toronto Blue Jays -1.5",
            stake=10,
            odds=-110,
        )
        self.assertEqual(wager.selection, "1h -1.5 toronto blue jays")

    def test_does_not_treat_three_digit_odds_as_a_spread(self):
        wager = ParsedWager(
            selection="Chicago White Sox 350",
            stake=10,
            odds=350,
        )
        self.assertEqual(wager.selection, "chicago white sox 350")

    def test_does_not_treat_golf_round_number_as_a_spread(self):
        wager = ParsedWager(
            selection=("Maverick McNealy 2 Ball - Round 3, Keegan Bradley Matchup - Round 3"),
            stake=5000,
            odds=210,
        )
        self.assertEqual(
            wager.selection,
            "maverick mcnealy 2 ball - round 3, keegan bradley matchup - round 3",
        )

    def test_normalizes_total_words_inside_a_parlay(self):
        wager = ParsedWager(
            selection="1.5 Blue Jays, Over 6.5 Orioles/Tigers",
            stake=10,
            odds=100,
        )
        self.assertEqual(wager.selection, "1.5 blue jays, o6.5 orioles/tigers")

    def test_puts_player_prop_line_before_player_name(self):
        wager = ParsedWager(
            selection="Justin Herbert O21.5 Pass Completions",
            stake=2000,
            odds=-125,
        )
        self.assertEqual(wager.selection, "o21.5 justin herbert pass completions")

    def test_rejects_invalid_numbers(self):
        with self.assertRaises(ValidationError):
            ParsedWager(selection="test", stake=-1, odds=0)

    def test_accepts_real_six_digit_long_parlay_odds(self):
        wager = ParsedWager(selection="5-leg parlay", stake=25, odds=138044)

        self.assertEqual(wager.odds, 138044)

    def test_receipt_lists_added_rows(self):
        outcome = BatchOutcome(batch_id="S-123", rows_written=[10, 11], wagers_added=2)
        self.assertEqual(
            outcome.receipt(),
            "Added 2 bets to Zac Wagers (rows 10\u201311)\nBatch: S-123",
        )

    def test_receipt_uses_singular_bet(self):
        outcome = BatchOutcome(batch_id="S-ONE", rows_written=[7], wagers_added=1)
        self.assertEqual(
            outcome.receipt(), "Added 1 bet to Zac Wagers (row 7)\nBatch: S-ONE"
        )

    def test_receipt_with_nothing_added(self):
        self.assertEqual(
            BatchOutcome(batch_id="S-NONE").receipt(), "No new bets added\nBatch: S-NONE"
        )

    def test_receipt_full_layout(self):
        outcome = BatchOutcome(
            batch_id="S-FULL",
            rows_written=[20, 12, 15],
            wagers_added=3,
            flagged_wagers=1,
            wagers_graded=2,
            duplicates=["ml yankees \u00b7 $2,000 \u00b7 -110 \u2192 already in row 4"],
            rejected_items=1,
            rejection_reasons=[
                "Bet ending 3915: two legs unreadable; resend a clearer screenshot."
            ],
            warnings=["Angels ML is missing odds"],
        )
        self.assertEqual(
            outcome.receipt(),
            "Added 3 bets to Zac Wagers (rows 12, 15, 20)\n"
            "1 duplicate skipped:\n"
            "- ml yankees \u00b7 $2,000 \u00b7 -110 \u2192 already in row 4\n"
            "1 bet has cell notes to check\n"
            "2 graded from the screenshot\n"
            "Not written (resend these):\n"
            "- Bet ending 3915: two legs unreadable\n"
            "Angels ML is missing odds\n"
            "Batch: S-FULL",
        )

    def test_receipt_pluralizes_duplicates_and_flags(self):
        outcome = BatchOutcome(
            batch_id="S-PLURAL", duplicates=["a", "b"], flagged_wagers=2,
        )
        receipt = outcome.receipt()
        self.assertIn("\n2 duplicates skipped:\n- a\n- b\n", receipt)
        self.assertIn("\n2 bets have cell notes to check\n", receipt)

    def test_receipt_truncates_long_duplicate_and_rejection_lists(self):
        outcome = BatchOutcome(
            batch_id="S-LONG",
            duplicates=[f"dup {index}" for index in range(17)],
            rejection_reasons=[f"reason {index}" for index in range(12)],
        )
        receipt = outcome.receipt()
        self.assertIn("- dup 14\n- +2 more\n", receipt)
        self.assertNotIn("dup 15", receipt)
        self.assertIn("- reason 9\n- +2 more\n", receipt)
        self.assertNotIn("reason 10", receipt)

    def test_receipt_falls_back_to_the_first_sentence_for_an_unrecognized_reason(self):
        outcome = BatchOutcome(
            batch_id="S-ODD",
            rejected_items=1,
            rejection_reasons=["some other reason the templates do not cover. More text."],
        )
        receipt = outcome.receipt()
        self.assertIn("- some other reason the templates do not cover\n", receipt)
        self.assertNotIn("More text", receipt)

    def test_receipt_never_claims_success_when_a_wager_went_missing(self):
        outcome = BatchOutcome(
            batch_id="S-LOST",
            rows_written=[3, 4, 5],
            wagers_added=3,
            rejected_items=1,
            rejection_reasons=[format_unaccounted_rejection(2)],
        )

        receipt = outcome.receipt()

        self.assertTrue(outcome.has_unaccounted_wagers)
        self.assertTrue(receipt.startswith("INCOMPLETE - some bets may be missing\n"))
        self.assertIn("- 2 wagers detected but not returned", receipt)

    def test_an_ordinary_rejection_is_not_treated_as_a_missing_wager(self):
        outcome = BatchOutcome(
            batch_id="S-OK",
            wagers_added=3,
            rows_written=[1, 2, 3],
            rejected_items=1,
            rejection_reasons=["ml guardians: odds missing \u2014 resend full bet."],
        )

        self.assertFalse(outcome.has_unaccounted_wagers)
        self.assertNotIn("INCOMPLETE", outcome.receipt())
        self.assertTrue(outcome.receipt().startswith("Added 3 bets"))

    def test_format_unaccounted_rejection_is_singular_for_one(self):
        self.assertEqual(format_unaccounted_rejection(1), "1 wager detected but not returned")

    def test_format_row_list(self):
        self.assertEqual(format_row_list([]), "")
        self.assertEqual(format_row_list([12]), "row 12")
        self.assertEqual(format_row_list([15, 12, 13, 14]), "rows 12\u201315")
        self.assertEqual(format_row_list([20, 12, 15]), "rows 12, 15, 20")

    def test_describe_wager(self):
        def sheet(**fields):
            base = {"event_date": None, "book": None, "selection": "ml kansas",
                    "stake": Decimal("2000"), "odds": -110}
            return SheetWager(**{**base, **fields})

        self.assertEqual(describe_wager(sheet()), "ml kansas \u00b7 $2,000 \u00b7 -110")
        self.assertEqual(
            describe_wager(sheet(stake=Decimal("12.5"), odds=150)),
            "ml kansas \u00b7 $12.50 \u00b7 +150",
        )
        self.assertEqual(
            describe_wager(sheet(selection=None, stake=None, odds=None)),
            "unreadable selection",
        )

    def test_sheet_wager_flagged_only_by_notes_or_non_book_uncertainty(self):
        base = {"event_date": "8/3/26", "book": None, "selection": "ml kansas",
                "stake": Decimal("2000"), "odds": -110}
        self.assertFalse(SheetWager(**base, uncertain_fields={TargetField.BOOK}).flagged)
        self.assertTrue(SheetWager(**base, notes={"odds": "odds unclear; check"}).flagged)
        self.assertTrue(SheetWager(**base, uncertain_fields={TargetField.STAKE}).flagged)
        self.assertFalse(SheetWager(**base).is_bonus)


if __name__ == "__main__":
    unittest.main()
