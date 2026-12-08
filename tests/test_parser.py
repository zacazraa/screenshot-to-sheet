import asyncio
import time
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from slipbot import parser as parser_module
from slipbot.models import (
    BatchOutcome,
    ParsedBatch,
    ParsedWager,
    TargetField,
    WagerGrade,
)
from slipbot.parser import (
    BetslipParser,
    _generic_total,
    _normalize_selection,
    _reconcile_rejection_details,
)
from slipbot.reconciliation import (
    AcceptedWagerDecision,
    ObservationSource,
    ReconciliationEvidence,
    WagerObservation,
    WagerReconciler,
)


def reconcile_views(wagers, screenshot_indices=None):
    """Reconcile readings as the parser does; one shared chunk source by default."""
    indices = screenshot_indices or [0] * len(wagers)
    observations = tuple(
        WagerObservation(
            observation_id=f"view-{position}",
            source=ObservationSource(
                source_id=f"screenshot-{index}",
                kind="screenshot",
                ordinal=index,
                frame_start=index,
                frame_end=index,
            ),
            wager=wager,
        )
        for position, (wager, index) in enumerate(zip(wagers, indices, strict=True))
    )
    return WagerReconciler().reconcile(ReconciliationEvidence(observations=observations))


def sheet_rows(wagers, screenshot_indices=None):
    return BetslipParser._to_sheet_wagers(reconcile_views(wagers, screenshot_indices).accepted)


def bare_parser():
    parser = object.__new__(BetslipParser)
    parser.primary_model = "primary"
    parser.fallback_model = "fallback"
    return parser


class ParserCacheVersionTests(unittest.TestCase):
    def test_cache_version_includes_reconciliation_rules(self) -> None:
        with TemporaryDirectory() as directory:
            instructions = Path(directory) / "contract.md"
            instructions.write_text("fixture contract", encoding="utf-8")
            parser = BetslipParser(
                client=object(),
                budget=object(),
                primary_model="gpt-5.6-luna",
                fallback_model="gpt-5.6-luna",
                instructions_file=instructions,
            )
            version = parser.cache_version
            parser.MAX_IMAGES_PER_REQUEST += 1
            self.assertNotEqual(version, parser.cache_version)
            parser.MAX_IMAGES_PER_REQUEST -= 1
            parser.SCREENSHOT_OVERLAP += 1
            self.assertNotEqual(version, parser.cache_version)
            parser.SCREENSHOT_OVERLAP -= 1
            self.assertEqual(version, parser.cache_version)
            parser.primary_model = "another-model"
            self.assertNotEqual(version, parser.cache_version)
            for filename in ("models.py", "identity.py", "book_codes.py", "reconciliation.py"):
                self.assertIn(filename, Path(parser_module.__file__).read_text())

    def test_video_entry_points_are_gone(self) -> None:
        for name in ("parse_video", "_inventory_windows", "_reconcile_video_inventory",
                     "_request_inventory"):
            self.assertFalse(hasattr(BetslipParser, name), name)


class SheetConversionTests(unittest.TestCase):
    def test_book_column_is_blank_and_detected_book_is_a_note(self):
        [row] = BetslipParser._to_sheet_wagers([
            AcceptedWagerDecision(
                wager=ParsedWager(event_date="8/1/26", book_code="CZR", selection="ml angels",
                                  stake=2000, odds=145),
                observation_ids=("only",),
            )
        ])

        self.assertIsNone(row.book)
        self.assertEqual(row.book_name, "Caesars (CZR)")
        self.assertEqual(row.source_book_code, "CZR")
        self.assertEqual(row.uncertain_fields, {TargetField.BOOK})
        self.assertFalse(row.flagged)
        self.assertFalse(row.is_bonus)
        self.assertEqual(row.stake, Decimal("2000"))

    def test_unknown_book_code_is_passed_through_and_missing_book_is_none(self):
        rows = BetslipParser._to_sheet_wagers([
            AcceptedWagerDecision(
                wager=ParsedWager(selection="ml angels", stake=10, odds=100, book_code=code),
                observation_ids=(f"{code}",),
            )
            for code in ("Fliff", None)
        ])

        self.assertEqual([row.book_name for row in rows], ["Fliff", None])
        self.assertTrue(all(row.book is None for row in rows))

    def test_notes_become_cell_notes_and_uncertain_fields(self):
        [row] = BetslipParser._to_sheet_wagers([
            AcceptedWagerDecision(
                wager=ParsedWager(selection="ml angels", stake=2000, odds=None),
                observation_ids=("only",),
                notes={"odds": "odds not visible", "event_date": "date not visible",
                       "grade": "not a sheet field"},
            )
        ])

        self.assertEqual(row.notes, {"odds": "odds not visible",
                                     "event_date": "date not visible",
                                     "book": "sportsbook not identified"})
        self.assertEqual(
            row.uncertain_fields, {TargetField.BOOK, TargetField.ODDS, TargetField.DATE}
        )
        self.assertTrue(row.flagged)

    def test_identified_book_needs_no_extra_note(self):
        [row] = BetslipParser._to_sheet_wagers([
            AcceptedWagerDecision(
                wager=ParsedWager(selection="ml angels", stake=50, odds=145, book_code="FD"),
                observation_ids=("only",),
            )
        ])
        self.assertEqual(row.book_name, "FanDuel (FD)")
        self.assertNotIn("book", row.notes)

    def test_bonus_wager_is_written_and_marked(self):
        [row] = BetslipParser._to_sheet_wagers([
            AcceptedWagerDecision(
                wager=ParsedWager(selection="ml angels", stake=50, odds=145, is_cash=False),
                observation_ids=("only",),
            )
        ])

        self.assertTrue(row.is_bonus)

    def test_every_decision_becomes_a_row_even_without_a_selection(self):
        rows = BetslipParser._to_sheet_wagers([
            AcceptedWagerDecision(wager=ParsedWager(selection=None), observation_ids=("a",)),
            AcceptedWagerDecision(wager=ParsedWager(selection="[?]"), observation_ids=("b",)),
        ])

        self.assertEqual([row.selection for row in rows], ["[?]", "[?]"])

    def test_literal_ou_total_is_written_with_a_note(self):
        [row] = sheet_rows([
            ParsedWager(selection="o/u10.5 athletics/tigers", stake=2000, odds=145)
        ])

        self.assertEqual(row.selection, "o/u10.5 athletics/tigers")
        self.assertEqual(row.notes["selection"], "over/under side unclear")
        self.assertIn(TargetField.SELECTION, row.uncertain_fields)

    def test_flag_only_country_parlay_is_written_with_a_note(self):
        [row] = sheet_rows([
            ParsedWager(
                event_date="7/25/26",
                book_code="FAN",
                selection="ml czech republic, ml italy, ml russia",
                stake=500,
                odds=769,
                evidence="flag-only country icons; no printed team names",
                expected_leg_count=3,
            )
        ])

        self.assertEqual(row.selection, "ml czech republic, ml italy, ml russia")
        self.assertEqual(row.notes, {"selection": "team read from flags only; check"})

    def test_printed_country_names_are_not_noted(self):
        [row] = sheet_rows([
            ParsedWager(
                event_date="7/25/26",
                book_code="FAN",
                selection="ml poland, ml uzbekistan, ml russia",
                stake=500,
                odds=769,
                evidence="printed team names visible in expanded legs",
                expected_leg_count=3,
            )
        ])

        self.assertEqual(row.notes, {})

    def test_unusable_question_mark_selection_is_written_with_notes(self):
        [row] = sheet_rows([ParsedWager(selection="[?]", stake=None, odds=None)])

        self.assertEqual(row.selection, "[?]")
        self.assertEqual(row.notes["selection"], "part of the selection unreadable")
        self.assertEqual(row.notes["stake"], "stake not visible")
        self.assertEqual(row.notes["odds"], "odds not visible")

    def test_partially_unreadable_selection_is_written_with_a_note(self):
        [row] = sheet_rows([
            ParsedWager(selection="o0.5 turner hits, [?]", stake=100, odds=200)
        ])

        self.assertEqual(row.selection, "o0.5 turner hits, [?]")
        self.assertEqual(row.notes["selection"], "part of the selection unreadable")

    def test_known_moneyline_with_cropped_side_is_written_as_question_mark(self):
        [row] = sheet_rows([
            ParsedWager(
                event_date="7/30/26",
                book_code="CZR",
                selection="ml ?",
                stake=2000,
                odds=175,
                bet_id="6948f3e3-8c45-11f1-89b8-79125c2ffc80",
                grade=WagerGrade.LOST,
                uncertain_fields=["selection"],
            )
        ])

        self.assertEqual(row.selection, "ml ?")
        self.assertEqual(row.notes, {"selection": "selected side cut off in the screenshot"})
        self.assertIn(TargetField.SELECTION, row.uncertain_fields)
        self.assertEqual(row.bet_id, "6948f3e3-8c45-11f1-89b8-79125c2ffc80")

    def test_sheet_conversion_normalizes_selection_consistently(self):
        [row] = sheet_rows([
            ParsedWager(selection="Under 2.5 Harden 3 Point Shots Made", stake=300, odds=285)
        ])
        self.assertEqual(row.selection, "u2.5 harden 3pm")


class SelectionNormalizationTests(unittest.TestCase):
    def test_full_franchise_names_are_shortened_to_team_names(self):
        cases = {
            "new york yankees ml": "ml yankees",
            "1.5 new york yankees, o9.0 new york yankees/chicago cubs": (
                "1.5 yankees, o9.0 yankees/cubs"
            ),
            "super bowl buffalo bills": "super bowl bills",
            "connecticut sun ml": "ml sun",
            "1.5 washington mystics": "1.5 mystics",
            "san francisco giants ml, san diego padres ml": "ml giants, ml padres",
            "pittsburgh pirates ml, u7.5 texas rangers/seattle mariners": (
                "ml pirates, u7.5 rangers/mariners"
            ),
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(_normalize_selection(source), expected)

    def test_bare_team_picks_are_written_as_moneylines(self):
        cases = {
            "Troy": "ml troy trojans",
            "Kings, Golden Knights, Mammoth": "ml kings, ml golden knights, ml mammoth",
            "Liverpool, Rays, Devils": "ml liverpool, ml rays, ml devils",
            "Louisville, -33.5 Stanford, Notre Dame": (
                "ml louisville cardinals, -33.5 stanford cardinal, ml notre dame fighting irish"
            ),
            "Georgia Tech Yellow Jackets, Middle Tennessee Blue Raiders": (
                "ml georgia tech yellow jackets, ml middle tennessee blue raiders"
            ),
            "Great White, Eastern Conference Winner Celtics": (
                "great white, eastern conference winner celtics"
            ),
            "yes, yes": "yes, yes",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(_normalize_selection(source), expected)

    def test_league_prefix_is_removed_from_top_goalscorer(self):
        self.assertEqual(
            _normalize_selection("MLS Top Goalscorer Petar Musa"),
            "top goalscorer petar musa",
        )

    def test_one_plus_home_run_legs_use_last_names(self):
        self.assertEqual(
            _normalize_selection("1+ HR Alejandro Kirk, 1+ HR Francisco Lindor"),
            "1+ hr kirk, 1+ hr lindor",
        )

    def test_normalizes_made_three_point_market_to_3pm(self):
        for selection in (
            "u2.5 Harden 3 point shots made",
            "o1.5 Adebayo 3-point shots made",
            "u3.5 Ball three-point shots made",
        ):
            with self.subTest(selection=selection):
                self.assertRegex(_normalize_selection(selection), r"^[ou]\d+\.\d+ \w+ 3pm$")

    def test_abbreviates_common_player_stats(self):
        cases = {
            "o24.5 Banchero points": "o24.5 banchero pts",
            "u10.5 Wembanyama rebounds": "u10.5 wembanyama reb",
            "o6.5 Young assists": "o6.5 young ast",
            "o1.5 Turner blocks": "o1.5 turner blk",
            "u1.5 Holiday steals": "u1.5 holiday stl",
            "o21.5 Herbert pass completions": "o21.5 herbert comp",
            "u5.5 Cole strikeouts": "u5.5 cole k",
            "o2.5 Judge total bases": "o2.5 judge tb",
            "o3.5 Matthews shots on goal": "o3.5 matthews sog",
        }
        for selection, expected in cases.items():
            with self.subTest(selection=selection):
                self.assertEqual(_normalize_selection(selection), expected)

    def test_formats_draftkings_golf_markets_as_separate_concise_legs(self):
        selection = "Maverick McNealy 2 Ball - Round 3, Keegan Bradley Matchup - Round 3"
        self.assertEqual(
            _normalize_selection(selection),
            "r3 2ball maverick mcnealy, r3 matchup keegan bradley",
        )

    def test_detects_totals_missing_a_matchup(self):
        for selection in ("Under 5.5", "over 189.5", "u5.5", "o 6.5"):
            with self.subTest(selection=selection):
                self.assertTrue(_generic_total(selection))

    def test_accepts_complete_game_total(self):
        self.assertFalse(_generic_total("u5.5 white sox/yankees"))


class ViewReconciliationTests(unittest.TestCase):
    """Regressions formerly covered by parser-side dedup helpers, now via the reconciler."""

    def test_later_settled_view_grades_same_bet_id(self):
        rows = sheet_rows([
            ParsedWager(selection="New York Yankees ML", stake=100, odds=-110, bet_id="BET-1"),
            ParsedWager(selection="New York Yankees ML", stake=100, odds=-110, bet_id="BET-1",
                        grade=WagerGrade.WON),
        ], [0, 1])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].grade, WagerGrade.WON)
        self.assertEqual(rows[0].selection, "ml yankees")
        self.assertIsNone(rows[0].book)

    def test_conflicting_grades_for_same_bet_id_are_left_ungraded(self):
        rows = sheet_rows([
            ParsedWager(selection="ml yankees", stake=100, odds=-110, bet_id="DK-CONFLICT",
                        grade=WagerGrade.WON),
            ParsedWager(selection="ml yankees", stake=100, odds=-110, bet_id="DK-CONFLICT",
                        grade=WagerGrade.LOST),
        ], [0, 1])

        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0].grade)

    def test_same_id_views_keep_the_latest_parlay_date(self):
        early = ParsedWager(
            event_date="7/23/26",
            selection="ml tigers, mls cup whitecaps",
            stake=2500,
            odds=1090,
            bet_id="26293829033316208",
        )
        late = early.model_copy(update={"event_date": "12/18/26"})

        result = reconcile_views([early, late], [0, 1])

        self.assertEqual(len(result.accepted), 1)
        self.assertEqual(result.accepted[0].wager.event_date, "12/18/26")
        self.assertEqual(result.diagnostics[0].code, "optional_date_conflict")

    def test_partial_view_ignores_total_team_order(self):
        complete = ParsedWager(
            event_date="7/28/26",
            selection="u189.5 sun/mystics",
            stake=2000,
            grade=WagerGrade.WON,
            bet_id="5b6f4313-8ae3-11f1-87a8-8b163579e427",
        )
        partial = ParsedWager(
            event_date="7/28/26",
            selection="u189.5 mystics/sun",
            stake=2000,
            grade=WagerGrade.WON,
        )

        result = reconcile_views([partial, complete])

        self.assertEqual(len(result.accepted), 1)
        self.assertEqual(result.accepted[0].wager.bet_id, complete.bet_id)
        self.assertIn(
            result.accepted[0].wager.selection, {"u189.5 sun/mystics", "u189.5 mystics/sun"}
        )

    def test_partial_view_ignores_a_mismatched_book_badge(self):
        first = ParsedWager(book_code="FD", selection="5.5 blue jays", stake=2000, odds=-150)
        second = ParsedWager(
            event_date="7/28/26",
            book_code="CZR",
            selection="5.5 blue jays",
            stake=2000,
            odds=-150,
            bet_id="6a1d38d3-8aec-11f1-bf2e-cf1c2c2783fc",
        )

        result = reconcile_views([first, second])

        self.assertEqual(len(result.accepted), 1)
        self.assertEqual(result.accepted[0].wager.bet_id, second.bet_id)
        self.assertEqual(result.diagnostics[0].code, "sportsbook_conflict")

    def test_partial_crop_view_is_merged_with_complete_view_in_same_screenshot(self):
        complete = ParsedWager(
            event_date="7/28/26",
            selection="-2.5 rangers",
            stake=2000,
            odds=None,
            grade=WagerGrade.WON,
        )
        partial = complete.model_copy(update={"event_date": None})

        result = reconcile_views([complete, partial])

        self.assertEqual(len(result.accepted), 1)
        self.assertEqual(result.accepted[0].wager.event_date, "7/28/26")

    def test_one_bet_id_seen_on_two_screenshots_is_still_one_wager(self):
        wager = ParsedWager(
            event_date="7/28/26",
            selection="ml yankees",
            stake=2000,
            odds=-110,
            bet_id="8206d6f3-8ae2-11f1-9b77-619934d23a87",
        )
        partial = wager.model_copy(update={"event_date": None})

        self.assertEqual(len(reconcile_views([partial, wager], [0, 5]).accepted), 1)

    def test_two_identical_wagers_with_distinct_ids_survive_hidden_id_view(self):
        first = ParsedWager(
            event_date="8/2/26",
            selection="ml orioles",
            stake=2000,
            odds=125,
            bet_id="61f0b5a3-8e9b-11f1-89b8-79125c2ffc80",
        )
        second = first.model_copy(update={"bet_id": "a2f7c2b3-8e9b-11f1-89b8-79125c2ffc80"})
        hidden_id = first.model_copy(update={"bet_id": None})

        result = reconcile_views([hidden_id, second, first])

        self.assertEqual(
            {decision.wager.bet_id for decision in result.accepted},
            {first.bet_id, second.bet_id},
        )
        self.assertEqual(len(result.accepted), 2)

    def test_two_distinct_bet_ids_are_never_merged_however_similar(self):
        first = ParsedWager(
            event_date="7/28/26",
            selection="u189.5 sun/mystics",
            stake=2000,
            grade=WagerGrade.WON,
            bet_id="5b6f4313-8ae3-11f1-87a8-8b163579e427",
        )
        second = first.model_copy(update={"bet_id": "a137a343-8ae3-11f1-87a8-8b163579e427"})

        self.assertEqual(len(reconcile_views([first, second]).accepted), 2)

    def test_a_short_numeric_ticket_never_merges_on_similarity(self):
        first = ParsedWager(
            event_date="7/28/26",
            selection="ml yankees",
            stake=2000,
            odds=-110,
            bet_id="26301903033036908",
        )
        second = first.model_copy(update={"bet_id": "26301903033036905"})

        self.assertEqual(len(reconcile_views([first, second]).accepted), 2)

    def test_three_overlapping_screenshots_keep_card_order_and_ids(self):
        over = ParsedWager(
            event_date="8/1/26",
            book_code="CZR",
            selection="o4.5 brewers/angels",
            stake=2000,
            odds=115,
            bet_id="dad39593-8e21-11f1-89b8-79125c2ffc80",
            grade=WagerGrade.LOST,
        )
        angels = ParsedWager(
            event_date="8/1/26",
            book_code="CZR",
            selection="ml angels",
            stake=2000,
            odds=None,
            grade=WagerGrade.LOST,
            uncertain_fields=["odds"],
        )
        under = ParsedWager(
            event_date="8/1/26",
            book_code="CZR",
            selection="u10.5 tigers/athletics",
            stake=2000,
            odds=145,
            bet_id="ae78ef23-8e22-11f1-87a8-8b163579e427",
            grade=WagerGrade.LOST,
        )
        views = [
            over,
            angels,
            under.model_copy(update={"bet_id": None, "grade": None}),
            over.model_copy(update={"bet_id": None}),
            under,
            over.model_copy(update={"odds": None, "bet_id": None}),
        ]

        rows = sheet_rows(views, [0, 0, 1, 1, 2, 2])

        self.assertEqual(
            [row.selection for row in rows],
            ["o4.5 brewers/angels", "ml angels", "u10.5 tigers/athletics"],
        )
        self.assertEqual(rows[0].bet_id, over.bet_id)
        self.assertEqual(rows[2].bet_id, under.bet_id)
        self.assertEqual(rows[1].notes["odds"], "odds not visible")


class BatchMergeTests(unittest.TestCase):
    def test_fallback_cannot_drop_a_valid_primary_wager(self):
        primary = ParsedBatch(
            wagers=[
                ParsedWager(event_date="7/31/26", selection="yankees ml", stake=100, odds=-110,
                            bet_id="A"),
                ParsedWager(event_date="7/31/26", selection="o8.5 mets/braves", stake=200,
                            odds=105, bet_id="B"),
            ]
        )
        fallback = ParsedBatch(wagers=[primary.wagers[0]])
        reconciled = BetslipParser._reconcile_batches(primary, fallback)
        self.assertEqual([wager.bet_id for wager in reconciled.wagers], ["A", "B"])

    def test_same_stake_and_odds_do_not_merge_distinct_wagers(self):
        primary = ParsedBatch(wagers=[
            ParsedWager(event_date="7/31/26", selection="ml yankees", stake=2000, odds=-110)
        ])
        fallback = ParsedBatch(wagers=[
            ParsedWager(event_date="7/31/26", selection="ml mets", stake=2000, odds=-110)
        ])

        reconciled = BetslipParser._reconcile_batches(primary, fallback)

        self.assertEqual(
            [wager.selection for wager in reconciled.wagers], ["ml mets", "ml yankees"]
        )

    def test_fallback_filling_in_a_missing_field_does_not_duplicate_the_wager(self):
        primary = ParsedBatch(wagers=[
            ParsedWager(event_date=None, selection="-12.5 lynx", stake=2000, odds=-115)
        ])
        fallback = ParsedBatch(wagers=[
            ParsedWager(event_date="7/28/26", selection="-12.5 lynx", stake=2000, odds=-115,
                        bet_id="7be08133-8ae4-11f1-9ad0-51eab3bc7e43")
        ])

        reconciled = BetslipParser._reconcile_batches(primary, fallback)

        self.assertEqual(len(reconciled.wagers), 1)
        self.assertEqual(reconciled.wagers[0].event_date, "7/28/26")
        self.assertEqual(reconciled.wagers[0].bet_id, "7be08133-8ae4-11f1-9ad0-51eab3bc7e43")

    def test_reconcile_keeps_the_higher_card_count_of_the_two_passes(self):
        primary = ParsedBatch(wagers=[], visible_card_count=1)
        fallback = ParsedBatch(wagers=[], visible_card_count=5)

        self.assertEqual(BetslipParser._reconcile_batches(primary, fallback).visible_card_count, 5)
        self.assertEqual(BetslipParser._reconcile_batches(fallback, primary).visible_card_count, 5)

    def test_fallback_recovery_clears_primary_rejection(self):
        primary = ParsedBatch(rejected_items=1, rejected_details=["wager unreadable"])
        recovered = ParsedBatch(wagers=[
            ParsedWager(
                event_date="7/28/26",
                selection="-17.5 lynx",
                stake=2000,
                odds=-115,
                bet_id="e5198003-8aec-11f1-bf2e-c1fc2c2783fc",
                grade=WagerGrade.LOST,
            )
        ])

        result = BetslipParser._reconcile_batches(primary, recovered)

        self.assertEqual(len(result.wagers), 1)
        self.assertEqual(result.rejected_items, 0)
        self.assertEqual(result.rejected_details, [])

    def test_reconcile_keeps_identified_rejections_seen_by_either_pass(self):
        primary = ParsedBatch(
            rejected_items=2,
            rejected_details=[
                "Bet ending 059815: player names unreadable — resend full bet",
                "$500 +769 3-leg parlay: flag-only — resend full bet",
            ],
        )
        fallback = ParsedBatch(
            rejected_items=1,
            rejected_details=["$500 +769 3-leg parlay: flag-only — resend full bet"],
        )

        result = BetslipParser._reconcile_batches(primary, fallback)

        self.assertEqual(result.rejected_items, 2)
        self.assertEqual(
            result.rejected_details,
            [
                "$500 +769 3-leg parlay: flag-only — resend full bet",
                "Bet ending 059815: player names unreadable — resend full bet",
            ],
        )

    def test_reconcile_uses_last_settling_date_for_a_parlay(self):
        def batch(date):
            return ParsedBatch(wagers=[ParsedWager(
                event_date=date, selection="ml tigers, mls cup whitecaps", stake=2500,
                odds=1090, expected_leg_count=2,
            )])

        result = BetslipParser._reconcile_batches(batch("12/18/26"), batch("7/23/26"))

        self.assertEqual(result.wagers[0].event_date, "12/18/26")

    def test_unaccounted_cards_counts_only_what_the_model_failed_to_report(self):
        accounted = ParsedBatch(
            wagers=[ParsedWager(selection="ml liberty", stake=2000, odds=115)],
            rejected_items=1,
            rejected_details=["one card unreadable"],
            visible_card_count=2,
        )
        self.assertEqual(accounted.unaccounted_cards, 0)

        dropped = ParsedBatch(
            wagers=[ParsedWager(selection="ml liberty", stake=2000, odds=115)],
            rejected_items=0,
            visible_card_count=3,
        )
        self.assertEqual(dropped.unaccounted_cards, 2)

        # An unreported count must never be read as "zero cards were visible".
        silent = ParsedBatch(wagers=[], rejected_items=0, visible_card_count=0)
        self.assertEqual(silent.unaccounted_cards, 0)


class FallbackTriggerTests(unittest.TestCase):
    def test_a_dropped_card_triggers_fallback(self):
        batch = ParsedBatch(
            wagers=[ParsedWager(selection="ml liberty", stake=2000, odds=115)],
            visible_card_count=4,
        )
        self.assertTrue(BetslipParser._needs_fallback(batch))

    def test_a_completely_empty_primary_result_triggers_fallback(self):
        batch = ParsedBatch(wagers=[], rejected_items=0, rejected_details=[])
        self.assertTrue(BetslipParser._needs_fallback(batch))

    def test_any_rejected_card_triggers_accuracy_fallback(self):
        batch = ParsedBatch(
            wagers=[ParsedWager(selection="ml liberty", stake=2000, odds=115)],
            rejected_items=1,
            rejected_details=["one card unreadable"],
        )
        self.assertTrue(BetslipParser._needs_fallback(batch))

    def test_generic_total_triggers_fallback(self):
        batch = ParsedBatch(wagers=[ParsedWager(selection="Under 5.5", stake=2000, odds=-135)])
        self.assertTrue(BetslipParser._needs_fallback(batch))

    def test_missing_date_and_reference_alone_does_not_trigger_fallback(self):
        batch = ParsedBatch(wagers=[
            ParsedWager(selection="philadelphia phillies ml", stake=500, odds=420)
        ])
        self.assertFalse(BetslipParser._needs_fallback(batch))

    def test_uncertain_sportsbook_alone_does_not_trigger_fallback(self):
        batch = ParsedBatch(wagers=[
            ParsedWager(selection="ml yankees", stake=500, odds=420, book_code=None,
                        uncertain_fields=["book_code"])
        ])
        self.assertFalse(BetslipParser._needs_fallback(batch))

    def test_non_cash_wager_alone_does_not_trigger_fallback(self):
        batch = ParsedBatch(wagers=[
            ParsedWager(selection="ml yankees", stake=500, odds=420, is_cash=False)
        ])
        self.assertFalse(BetslipParser._needs_fallback(batch))

    def test_reference_allows_legitimate_dated_crop_without_fallback(self):
        batch = ParsedBatch(wagers=[
            ParsedWager(selection="scottie scheffler, oklahoma city thunder", stake=500,
                        odds=625, bet_id="26046958937158")
        ])
        self.assertFalse(BetslipParser._needs_fallback(batch))

    def test_screenshot_request_constants(self):
        self.assertEqual(BetslipParser.MAX_IMAGES_PER_REQUEST, 6)
        self.assertEqual(BetslipParser.SCREENSHOT_OVERLAP, 2)
        self.assertEqual(BetslipParser.PRIMARY_CONCURRENCY, 3)

    def test_ocr_images_keep_original_pixel_detail(self):
        self.assertEqual(BetslipParser.IMAGE_DETAIL, "original")


class RejectionDetailTests(unittest.TestCase):
    def test_recovered_stake_odds_and_leg_count_clear_card_rejection(self):
        wagers = [ParsedWager(
            selection="-1.5 phillies, ml pirates, o8.5 diamondbacks/pirates",
            stake=1000,
            odds=669,
            expected_leg_count=3,
        )]
        details = ["$1000 +669 3-leg SGP Stack: team names unreadable — resend full bet"]

        self.assertEqual(_reconcile_rejection_details(wagers, details), [])

    def test_repeated_stake_odds_rejection_labels_collapse_to_one_card(self):
        details = [
            "$150 +5214 6-leg SGP stack: player names unreadable — resend full bet",
            "$150 +5214 6-leg SGP stack: legs unreadable — resend full bet",
            "$150 +5214 6-leg SGP Stack: player names unreadable — resend full bet",
        ]

        self.assertEqual(_reconcile_rejection_details([], details), [details[0]])

    def test_resolved_rejections_are_removed_but_bonus_details_are_reported(self):
        wagers = [
            ParsedWager(selection="ml diamondbacks", stake=2000, odds=195,
                        bet_id="3e6ef473-8af3-11f1-87a8-8b163579e427"),
            ParsedWager(selection="ml rockies", stake=2000, odds=350),
        ]
        bonus = "Over 7.5 Cubs/Cardinals: only Rewards Credits are shown; no cash wager."
        details = [
            bonus,
            "Bet ID 3e6ef473-8af3-11f1-87a8-8b163579e427: selection not visible.",
            "[?] rockies: selection unreadable; resend a clearer screenshot.",
        ]
        self.assertEqual(_reconcile_rejection_details(wagers, details), [bonus])

    def test_rejection_id_suffix_allows_one_ocr_character_error(self):
        wagers = [ParsedWager(selection="3.5 rockies", stake=2000, odds=-125,
                              bet_id="b1ba71a3-8af3-11f1-9ad0-51eab3bc7e43")]
        details = ["Bet ending c7e743: selection is cropped; resend a clearer view."]
        self.assertEqual(_reconcile_rejection_details(wagers, details), [])

    def test_a_rejection_sharing_one_team_with_an_accepted_bet_is_still_reported(self):
        wagers = [ParsedWager(selection="ml yankees", stake=2000, grade=WagerGrade.WON)]
        details = ["Yankees/Red Sox total: stake unreadable — resend full bet."]

        self.assertEqual(_reconcile_rejection_details(wagers, details), details)

    def test_a_total_rejection_is_not_resolved_by_the_opposite_side_of_that_total(self):
        wagers = [ParsedWager(selection="o186.5 sun/mystics", stake=2000,
                              grade=WagerGrade.LOST,
                              bet_id="a137a343-8ae7-11f1-87a8-8b163579e427")]
        details = ["Under 186.5: odds unreadable — resend full bet."]

        self.assertEqual(_reconcile_rejection_details(wagers, details), details)

    def test_anonymous_rejections_are_reported_not_dropped(self):
        wagers = [ParsedWager(selection="ml liberty", stake=2000)]
        details = [
            "unreadable wager: selection unreadable; resend a clearer screenshot.",
            "[?]: selection unreadable; resend a clearer screenshot.",
        ]
        self.assertEqual(_reconcile_rejection_details(wagers, details), details)


class ScreenshotParsingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Several-screenshot uploads run local OCR; keep tests hermetic.
        patcher = patch.object(parser_module, "screenshot_text", lambda path: "")
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_zero_odds_keep_the_card_with_a_note(self):
        parser = bare_parser()
        mixed_response = ParsedBatch.model_validate({
            "wagers": [
                {"selection": "ml yankees", "stake": 100, "odds": -110},
                {"selection": "ml mets", "stake": 100, "odds": 0},
            ],
            "visible_card_count": 2,
        })
        parser._request = AsyncMock(return_value=mixed_response)

        wagers, rejected, details = await parser.parse("S-MIXED-ODDS", [Path("screenshot.jpg")])

        self.assertEqual([wager.selection for wager in wagers], ["ml yankees", "ml mets"])
        self.assertIsNone(wagers[1].odds)
        self.assertEqual(wagers[1].notes["odds"], "odds not visible")
        self.assertNotIn("odds", wagers[0].notes)
        self.assertEqual(rejected, 0)
        self.assertEqual(details, [])

    async def test_transient_ai_failure_accounts_for_each_dispatched_attempt(self):
        with TemporaryDirectory() as directory:
            image = Path(directory) / "wager.jpg"
            image.write_bytes(b"wager")
            parsed = ParsedBatch(
                wagers=[ParsedWager(selection="ml yankees", stake=100, odds=110)],
                visible_card_count=1,
            )
            response = SimpleNamespace(
                output_parsed=parsed,
                usage=SimpleNamespace(input_tokens=100, output_tokens=20),
            )
            client = SimpleNamespace(
                responses=SimpleNamespace(
                    parse=AsyncMock(side_effect=[TimeoutError("temporary"), response])
                )
            )
            budget = SimpleNamespace(
                estimate_micros=lambda *_args: 500,
                reserve=Mock(return_value="AI-ONE"),
                record=Mock(),
                cancel=Mock(),
                abandon=Mock(),
            )
            parser = self._client_parser(client, budget, timeout=1)
            parser.AI_RETRY_DELAYS_SECONDS = (0,)

            wagers, rejected, details = await parser.parse("S-RETRY-AI", [image])

            self.assertEqual([wager.selection for wager in wagers], ["ml yankees"])
            self.assertEqual(rejected, 0)
            self.assertEqual(details, [])
            self.assertEqual(client.responses.parse.await_count, 2)
            self.assertEqual(budget.reserve.call_count, 2)
            budget.abandon.assert_called_once()
            budget.cancel.assert_not_called()

    async def test_request_timeout_excludes_waiting_for_a_request_slot(self):
        async def slow_parse(**_kwargs):
            await asyncio.sleep(0.15)
            return SimpleNamespace(
                output_parsed=ParsedBatch(),
                usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            )

        client = SimpleNamespace(responses=SimpleNamespace(parse=AsyncMock(
            side_effect=slow_parse)))
        budget = SimpleNamespace(
            estimate_micros=lambda *_args: 1, reserve=Mock(return_value="R"),
            record=Mock(), abandon=Mock(),
        )
        parser = self._client_parser(client, budget, timeout=0.25)
        parser.AI_RETRY_DELAYS_SECONDS = ()
        parser._request_limit = asyncio.Semaphore(1)
        content = [{"type": "input_text", "text": "contract"}]

        started = time.monotonic()
        results = await asyncio.gather(*(
            parser._budgeted_parse("S-SLOTS", f"model-{index}", content, ParsedBatch, 10)
            for index in range(3)
        ))

        # The third request waits ~0.3s for its slot, longer than the timeout,
        # yet each dispatched request finishes well inside it.
        self.assertGreater(time.monotonic() - started, 0.4)
        self.assertEqual(len(results), 3)
        budget.abandon.assert_not_called()

    async def test_cut_off_reply_is_retried_once_with_a_larger_limit(self):
        good = ParsedBatch(wagers=[])
        replies = [SimpleNamespace(output_parsed=None, usage=None),
                   SimpleNamespace(output_parsed=good, usage=None)]
        client = SimpleNamespace(responses=SimpleNamespace(parse=AsyncMock(side_effect=replies)))
        budget = SimpleNamespace(
            estimate_micros=lambda *_args: 1, reserve=Mock(return_value="R"),
            record=Mock(), abandon=Mock(),
        )
        parser = self._client_parser(client, budget, timeout=5)
        parser.AI_RETRY_DELAYS_SECONDS = ()
        content = [{"type": "input_text", "text": "contract"}]
        result = await parser._budgeted_parse("S-LONG", "model", content, ParsedBatch, 100)
        self.assertEqual(result, good)
        calls = client.responses.parse.await_args_list
        limits = [call.kwargs["max_output_tokens"] for call in calls]
        self.assertEqual(limits, [100, 200])

    async def test_dispatched_request_that_exceeds_the_timeout_fails(self):
        async def hung_parse(**_kwargs):
            await asyncio.sleep(1)

        client = SimpleNamespace(responses=SimpleNamespace(parse=AsyncMock(
            side_effect=hung_parse)))
        budget = SimpleNamespace(
            estimate_micros=lambda *_args: 1, reserve=Mock(return_value="R"),
            record=Mock(), abandon=Mock(),
        )
        parser = self._client_parser(client, budget, timeout=0.05)
        parser.AI_RETRY_DELAYS_SECONDS = ()
        content = [{"type": "input_text", "text": "contract"}]

        with self.assertRaises(parser_module.ParseError):
            await parser._budgeted_parse("S-HUNG", "model", content, ParsedBatch, 10)
        budget.abandon.assert_called_once()

    @staticmethod
    def _client_parser(client, budget, *, timeout):
        parser = BetslipParser.__new__(BetslipParser)
        parser.client = client
        parser.budget = budget
        parser.primary_model = "primary"
        parser.fallback_model = "fallback"
        parser.instructions = "contract"
        parser._code_version = "test"
        parser._request_limit = asyncio.Semaphore(3)
        parser.request_cache = None
        parser.request_timeout_seconds = timeout
        return parser

    async def test_large_partial_parlay_keeps_count_and_readable_legs(self):
        parser = bare_parser()
        incomplete = ParsedBatch(
            wagers=[ParsedWager(
                selection="1+ hits+runs+rbis trea turner, 1+ hits+runs+rbis nick gonzales",
                stake=1000,
                odds=336,
                expected_leg_count=7,
            )],
            visible_card_count=1,
        )
        parser._request = AsyncMock(return_value=incomplete)

        wagers, rejected, details = await parser.parse("S-INCOMPLETE-PARLAY",
                                                       [Path("shot.jpg")])

        self.assertEqual(len(wagers), 1)
        self.assertEqual(
            wagers[0].selection,
            "7-leg parlay: 1+ hits+runs+rbis trea turner, 1+ hits+runs+rbis nick gonzales",
        )
        self.assertEqual(wagers[0].notes["selection"], "only 2 of 7 legs readable")
        self.assertEqual((wagers[0].stake, wagers[0].odds), (1000, 336))
        self.assertEqual(rejected, 0)
        self.assertEqual(details, [])
        self.assertEqual(parser._request.await_count, 1)

    async def test_small_partial_parlay_is_written_after_a_fallback_attempt(self):
        parser = bare_parser()
        incomplete = ParsedBatch(
            wagers=[ParsedWager(selection="ml yankees, ml mets", stake=1000, odds=600,
                                expected_leg_count=3)],
            visible_card_count=1,
        )
        parser._request = AsyncMock(return_value=incomplete)

        wagers, rejected, _details = await parser.parse("S-THREE-LEG", [Path("shot.jpg")])

        self.assertEqual(parser._request.await_count, 2)
        self.assertEqual([w.selection for w in wagers], ["3-leg parlay: ml yankees, ml mets"])
        self.assertEqual(wagers[0].notes["selection"], "only 2 of 3 legs readable")
        self.assertEqual(rejected, 0)

    async def test_incomplete_total_receives_accuracy_fallback(self):
        parser = bare_parser()
        incomplete = ParsedBatch(
            wagers=[ParsedWager(selection="Under 5.5", stake=2000, odds=-135)],
            visible_card_count=1,
        )
        corrected = ParsedBatch(
            wagers=[ParsedWager(selection="u5.5 white sox/yankees", stake=2000, odds=-135)],
            visible_card_count=1,
        )
        parser._request = AsyncMock(side_effect=[incomplete, corrected])

        wagers, rejected, details = await parser.parse("S-UNCERTAIN", [Path("shot.jpg")])

        self.assertEqual(parser._request.await_count, 2)
        self.assertEqual([w.selection for w in wagers], ["u5.5 white sox/yankees"])
        self.assertEqual(rejected, 0)
        self.assertEqual(details, [])

    async def test_uncertain_matchup_team_is_written_with_a_note(self):
        parser = bare_parser()
        uncertain = ParsedBatch(
            wagers=[ParsedWager(selection="u5.5 yankees/[?]", stake=100, odds=-110,
                                uncertain_fields=["selection"])],
            visible_card_count=1,
        )
        parser._request = AsyncMock(return_value=uncertain)

        wagers, rejected, details = await parser.parse("S-UNCERTAIN-TEAM", [Path("shot.jpg")])

        self.assertEqual([w.selection for w in wagers], ["u5.5 yankees/[?]"])
        self.assertEqual(wagers[0].notes["selection"], "part of the selection unreadable")
        self.assertIn(TargetField.SELECTION, wagers[0].uncertain_fields)
        self.assertEqual(rejected, 0)
        self.assertEqual(details, [])

    async def test_generic_parlay_label_is_written_with_its_leg_count(self):
        parser = bare_parser()
        # The model reported the label without a separate leg count; the
        # count is taken from the label itself.
        generic = ParsedBatch(
            wagers=[ParsedWager(selection="3 leg SGP Stack", stake=1000, odds=669)],
            visible_card_count=1,
        )
        parser._request = AsyncMock(return_value=generic)

        wagers, rejected, details = await parser.parse("S-GENERIC-PARLAY", [Path("shot.jpg")])

        self.assertEqual([w.selection for w in wagers], ["3-leg parlay"])
        self.assertEqual(wagers[0].notes["selection"], "3-leg parlay; legs not readable")
        self.assertEqual(wagers[0].expected_leg_count, 3)
        self.assertEqual(parser._request.await_count, 2)
        self.assertEqual(rejected, 0)
        self.assertEqual(details, [])

    async def test_generic_parlay_label_with_known_leg_count_is_not_a_leg(self):
        # Source bug in reconciliation.finalize_wager: with expected_leg_count
        # already set, the generic label itself is shown as a leg
        # ("3-leg parlay: 3 leg sgp stack", "only 1 of 3 legs readable").
        parser = bare_parser()
        generic = ParsedBatch(
            wagers=[ParsedWager(selection="3 leg SGP Stack", stake=1000, odds=669,
                                expected_leg_count=3)],
            visible_card_count=1,
        )
        parser._request = AsyncMock(return_value=generic)

        wagers, _rejected, _details = await parser.parse("S-GENERIC-3", [Path("shot.jpg")])

        self.assertEqual([w.selection for w in wagers], ["3-leg parlay"])

    async def test_complete_parlay_matching_visible_leg_count_is_accepted(self):
        parser = bare_parser()
        complete = ParsedBatch(
            wagers=[ParsedWager(event_date="7/29/26", selection="ml giants, ml padres",
                                stake=1000, odds=260, expected_leg_count=2)],
            visible_card_count=1,
        )
        parser._request = AsyncMock(return_value=complete)

        wagers, rejected, details = await parser.parse("S-COMPLETE-PARLAY", [Path("shot.jpg")])

        self.assertEqual([w.selection for w in wagers], ["ml giants, ml padres"])
        self.assertEqual(wagers[0].notes, {"book": "sportsbook not identified"})
        self.assertEqual(rejected, 0)
        self.assertEqual(details, [])

    async def test_upload_date_anchors_the_year_and_flags_an_old_one(self):
        from datetime import date

        parser = bare_parser()
        seen = []

        async def request(_batch_id, _model, _images, instructions):
            seen.append(instructions)
            return ParsedBatch(wagers=[
                ParsedWager(event_date="10/17/25", selection="ml duke", stake=100, odds=150),
                ParsedWager(event_date="10/17/26", selection="ml kansas", stake=100, odds=150),
            ])

        parser._request = AsyncMock(side_effect=request)
        wagers, _rejected, _details = await parser.parse(
            "S-YEAR", [Path("a.jpg")], upload_date=date(2026, 10, 17))
        self.assertIn("uploaded on 10/17/26", seen[0])
        self.assertIn("check the year", wagers[0].notes["event_date"])
        self.assertNotIn("event_date", wagers[1].notes)

    async def test_second_passes_for_different_windows_run_side_by_side(self):
        parser = bare_parser()
        paths = [Path(f"shot-{index}.jpg") for index in range(14)]
        doubtful = ParsedBatch(wagers=[ParsedWager(selection="ml yankees", stake=None,
                                                   odds=-110)])
        running = peak = 0

        async def request(_batch_id, _model, _images, instructions):
            nonlocal running, peak
            if "Second-pass" not in instructions:
                return doubtful
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return doubtful

        parser._request = AsyncMock(side_effect=request)
        parser._audit_card_details = AsyncMock(
            side_effect=lambda _batch, _chunk, candidates, ocr_texts: (
                candidates, list(range(len(candidates))), set()
            )
        )
        await parser.parse("S-PARALLEL", paths)
        self.assertGreater(peak, 1)

    async def test_one_unreadable_group_keeps_the_other_bets_and_says_what_to_resend(self):
        parser = bare_parser()
        paths = [Path(f"shot-{index}.jpg") for index in range(10)]
        good = ParsedBatch(wagers=[ParsedWager(event_date="7/31/26", selection="yankees ml",
                                               stake=100, odds=-110)])

        async def request(_batch_id, _model, images, _instructions):
            if paths.index(images[0]) == 4:
                raise parser_module.ParseError("reply cut off")
            return good

        parser._request = AsyncMock(side_effect=request)
        parser._audit_card_details = AsyncMock(
            side_effect=lambda _batch, _chunk, candidates, ocr_texts: (
                candidates, list(range(len(candidates))), set()
            )
        )
        wagers, rejected, details = await parser.parse("S-PARTIAL", paths)
        self.assertEqual([wager.selection for wager in wagers], ["ml yankees"])
        self.assertEqual(details[0], "Screenshots 5–10 could not be read")
        self.assertTrue(BatchOutcome(batch_id="S", rejection_reasons=details)
                        .has_unaccounted_wagers)

    async def test_upload_fails_only_when_no_group_could_be_read(self):
        parser = bare_parser()
        parser._request = AsyncMock(side_effect=parser_module.ParseError("down"))
        with self.assertRaises(parser_module.ParseError):
            await parser.parse("S-DOWN", [Path("a.jpg"), Path("b.jpg")])

    async def test_screenshots_are_parsed_in_overlapping_groups(self):
        parser = bare_parser()
        batches = {
            0: ParsedBatch(wagers=[ParsedWager(event_date="7/31/26", selection="yankees ml",
                                               stake=100, odds=-110, bet_id="A")]),
            4: ParsedBatch(wagers=[ParsedWager(event_date="7/31/26", selection="mets ml",
                                               stake=100, odds=105, bet_id="B")]),
            8: ParsedBatch(wagers=[ParsedWager(event_date="7/31/26", selection="pirates ml",
                                               stake=100, odds=110, bet_id="C")]),
        }
        paths = [Path(f"shot-{index}.jpg") for index in range(14)]

        async def request(_batch_id, _model, images, _instructions):
            return batches[paths.index(images[0])]

        parser._request = AsyncMock(side_effect=request)
        parser._audit_card_details = AsyncMock(
            side_effect=lambda _batch, _chunk, candidates, ocr_texts: (
                candidates, list(range(len(candidates))), set()
            )
        )

        wagers, rejected, rejection_details = await parser.parse("S-SHOTS", paths)

        self.assertEqual(parser._request.await_count, 3)
        self.assertEqual(
            [paths.index(call.args[2][0]) for call in parser._request.await_args_list],
            [0, 4, 8],
        )
        self.assertEqual([len(call.args[2]) for call in parser._request.await_args_list],
                         [6, 6, 6])
        self.assertEqual([wager.bet_id for wager in wagers], ["A", "B", "C"])
        self.assertEqual([wager.selection for wager in wagers],
                         ["ml yankees", "ml mets", "ml pirates"])
        self.assertTrue(all(wager.book is None for wager in wagers))
        self.assertEqual(rejected, 0)
        self.assertEqual(rejection_details, [])

    async def test_last_group_is_aligned_to_the_final_screenshot(self):
        parser = bare_parser()
        parser._request = AsyncMock(return_value=ParsedBatch(rejected_items=1,
                                                             rejected_details=["x"]))
        paths = [Path(f"shot-{index}.jpg") for index in range(9)]

        await parser.parse("S-NINE", paths)

        primary_starts = [paths.index(call.args[2][0])
                          for call in parser._request.await_args_list
                          if call.args[1] == "primary"]
        self.assertEqual(primary_starts, [0, 3])

    async def test_primary_groups_run_concurrently_but_keep_screenshot_order(self):
        parser = bare_parser()
        active = 0
        max_active = 0
        paths = [Path(f"shot-{index}.jpg") for index in range(18)]

        async def request(_batch_id, _model, images, _instructions):
            nonlocal active, max_active
            start = paths.index(images[0])
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.01 * (16 - start) / 4)
            active -= 1
            return ParsedBatch(
                wagers=[ParsedWager(event_date="7/31/26", selection=f"ml team{start}",
                                    stake=100, odds=100 + start, bet_id=f"ID-{start}")],
                visible_card_count=1,
            )

        parser._request = AsyncMock(side_effect=request)
        parser._audit_card_details = AsyncMock(
            side_effect=lambda _batch, _chunk, candidates, ocr_texts: (
                candidates, list(range(len(candidates))), set()
            )
        )

        wagers, _rejected, _details = await parser.parse("S-CONCURRENT", paths)

        self.assertEqual(max_active, BetslipParser.PRIMARY_CONCURRENCY)
        self.assertEqual([wager.bet_id for wager in wagers], ["ID-0", "ID-4", "ID-8", "ID-12"])

    async def test_a_card_the_model_drops_is_reported_first(self):
        parser = bare_parser()
        # The model counts three cards, returns one and rejects one -- the
        # third would otherwise disappear in silence.
        dropped = ParsedBatch(
            wagers=[ParsedWager(event_date="7/31/26", selection="ml yankees", stake=100,
                                odds=-110, bet_id="A")],
            rejected_items=1,
            rejected_details=["Bet ending 9915: stake unreadable — resend full bet."],
            visible_card_count=3,
        )
        parser._request = AsyncMock(return_value=dropped)

        wagers, rejected, details = await parser.parse("S-DROP", [Path("shot.jpg")])

        self.assertEqual(len(wagers), 1)
        self.assertEqual(rejected, 2)
        self.assertEqual(details, [
            "1 wager detected but not returned",
            "Bet ending 9915: stake unreadable — resend full bet.",
        ])

    async def test_a_fully_accounted_batch_reports_no_missing_wagers(self):
        parser = bare_parser()
        complete = ParsedBatch(
            wagers=[ParsedWager(event_date="7/31/26", selection="ml yankees", stake=100,
                                odds=-110, bet_id="A")],
            visible_card_count=1,
        )
        parser._request = AsyncMock(return_value=complete)

        result = await parser.parse("S-OK", [Path("shot.jpg")])

        self.assertEqual(result.rejected, 0)
        self.assertEqual(result.rejection_reasons, [])
        self.assertEqual(parser._request.await_count, 1)
        self.assertEqual(result.wagers[0].card_id, result.audit["decisions"]["accepted"][0][
            "observation_ids"][0])
        self.assertEqual(result.audit["frames"], ["shot.jpg"])

    async def test_no_images_is_an_error(self):
        with self.assertRaises(parser_module.ParseError):
            await bare_parser().parse("S-EMPTY", [])


if __name__ == "__main__":
    unittest.main()
