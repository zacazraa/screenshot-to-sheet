import unittest
from datetime import date
from decimal import Decimal

from slipbot.duplicates import (
    collapse_batch_duplicates,
    date_serial,
    find_sheet_duplicates,
    recent_sheet_bets,
    selections_match,
)
from slipbot.models import SheetWager

TODAY = date(2026, 10, 17)


def wager(selection, stake=2000, odds=-110, event_date="10/17/26", **extra):
    return SheetWager(event_date=event_date, book=None, selection=selection,
                      stake=Decimal(str(stake)), odds=odds, **extra)


def sheet_row(serial, selection, stake, odds, book="XYZ-CZR"):
    # Canonical B:N positions: date, book, selection, notes, stake, odds, ...
    return [serial, book, selection, "", stake, odds, "", "P"]


class SelectionMatchTests(unittest.TestCase):
    def test_formatting_noise_is_ignored(self):
        self.assertTrue(selections_match("ML Kansas", "ml kansas"))
        self.assertTrue(selections_match("+10.5 charlotte", "10.5 charlotte"))
        self.assertTrue(selections_match("kansas st.", "kansas st"))
        self.assertTrue(selections_match("Over 54.5 cincinnati/west virginia",
                                         "o54.5 west virginia/cincinnati"))

    def test_parlay_leg_order_and_separator_do_not_matter(self):
        self.assertTrue(selections_match("ml capitals, ml kraken, ml panthers",
                                         "ML Panthers | ML Capitals | ML Kraken"))
        self.assertTrue(selections_match("7.5 indiana / texas / u39.5 lsu",
                                         "texas, 7.5 indiana, u39.5 lsu"))

    def test_different_bets_on_the_same_game_stay_distinct(self):
        self.assertFalse(selections_match("ml kansas", "ml kansas state"))
        self.assertFalse(selections_match("o64.5 kansas/kansas state",
                                          "u64.5 kansas/kansas state"))
        self.assertFalse(selections_match("-3.5 bills", "3.5 bills"))
        # Real Zac Wagers rows 1495/1505 and 1579/1581: same game, different lines.
        self.assertFalse(selections_match("u9.5 yankees/astros", "u10.5 astros/yankees"))
        self.assertFalse(selections_match("u42.5 brooksby/faria", "u49.5 brooksby/faria"))
        self.assertFalse(selections_match("ml chiefs, ml bills", "ml chiefs, ml bills, ml jets"))

    def test_partial_parlay_matches_its_complete_reading(self):
        self.assertTrue(selections_match("5-leg parlay: ml a, ml b",
                                         "ml a, ml b, ml c, ml d, ml e"))
        self.assertFalse(selections_match("5-leg parlay: ml a, ml z",
                                          "ml a, ml b, ml c, ml d, ml e"))

    def test_cropped_side_is_not_assumed_to_be_a_known_team(self):
        self.assertFalse(selections_match("ml ?", "ml kansas"))

    def test_one_character_typo_still_matches(self):
        self.assertTrue(selections_match("u6.5 astors/rays", "u6.5 astros/rays"))

    def test_college_mascots_and_school_names_compare_equal(self):
        # Real Zac Wagers rows 2321/2323: the same bet read two ways.
        self.assertTrue(selections_match("24.5 Georgia Tech Yellow Jackets", "24.5 georgia tech"))
        self.assertTrue(selections_match("24.5 yellow jackets", "24.5 georgia tech"))
        self.assertTrue(selections_match("u52.5 gators/longhorns", "u52.5 texas/florida"))
        self.assertTrue(selections_match("kansas st", "ml kansas state"))
        self.assertTrue(selections_match("ml Pittsburgh Panthers", "ml pitt"))

    def test_parlays_compare_leg_by_leg(self):
        self.assertFalse(selections_match("ml kansas, ml texas", "ml kansas, ml texas tech"))
        self.assertFalse(selections_match("ml utah, ml chiefs", "ml utep, ml chiefs"))
        self.assertFalse(selections_match("ml texans", "ml texas"))
        self.assertTrue(selections_match("ml celtics, ml lakers", "ml lakers, ml celtcs"))

    def test_line_position_and_accents_do_not_matter(self):
        self.assertTrue(selections_match("georgia tech 24.5", "24.5 georgia tech"))
        self.assertTrue(selections_match("jokić o25.5 pts", "jokic o25.5 pts"))

    def test_a_city_matches_its_own_teams_nickname(self):
        # Real XYZ-CZR rows 2344/2348: one bet, printed by city and by nickname.
        self.assertTrue(selections_match("u6.5 winnipeg/carolina", "u6.5 hurricanes/jets"))
        self.assertTrue(selections_match("ml carolina", "ml panthers"))
        self.assertTrue(selections_match("o8.5 new york/boston", "o8.5 red sox/yankees"))
        self.assertTrue(selections_match("ml tampa bay, ml dallas", "ml lightning, ml stars"))

    def test_a_city_never_matches_another_citys_team_or_line(self):
        self.assertFalse(selections_match("ml carolina", "ml jets"))
        self.assertFalse(selections_match("u6.5 winnipeg/carolina", "u5.5 hurricanes/jets"))
        self.assertFalse(selections_match("u6.5 winnipeg/carolina", "o6.5 hurricanes/jets"))
        self.assertFalse(selections_match("-1.5 carolina", "1.5 hurricanes"))

    def test_shared_mascots_never_pick_a_school(self):
        self.assertFalse(selections_match("ml tigers", "ml auburn"))
        self.assertFalse(selections_match("ml Carolina Panthers", "ml pittsburgh"))
        self.assertFalse(selections_match("georgia championship", "ml georgia"))


class SheetDuplicateTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            ["Date", "Book", "Selection"],
            sheet_row(date_serial(date(2026, 10, 17)), "ml pittsburgh", 451, -115),
            sheet_row(date_serial(date(2026, 10, 1)), "ml pittsburgh", 451, -115),
            ["", "", "^ MONTH ^"],
            sheet_row(date_serial(date(2026, 10, 17)), "u70.5 jayhawks/wildcats", "2000", "-114"),
        ]
        self.existing = recent_sheet_bets(self.rows, TODAY)

    def test_window_keeps_recent_rows_and_skips_dividers(self):
        self.assertEqual([bet.row for bet in self.existing], [2, 5])

    def test_exact_stats_match_an_existing_row(self):
        self.assertEqual(find_sheet_duplicates([wager("ml pittsburgh", 451, -115)],
                                               self.existing), [2])

    def test_any_differing_number_is_a_new_bet(self):
        candidates = [
            wager("ml pittsburgh", 452, -115),
            wager("ml pittsburgh", 451, -120),
            wager("ml pittsburgh", 451, -115, event_date="10/16/26"),
        ]
        self.assertEqual(find_sheet_duplicates(candidates, self.existing), [None] * 3)

    def test_rows_older_than_two_weeks_are_not_checked(self):
        old = wager("ml pittsburgh", 451, -115, event_date="10/1/26")
        self.assertEqual(find_sheet_duplicates([old], self.existing), [None])

    def test_text_numbers_in_the_sheet_still_compare(self):
        self.assertEqual(find_sheet_duplicates([wager("u70.5 wildcats/jayhawks", 2000, -114)],
                                               self.existing), [5])

    def test_missing_date_matches_on_the_other_stats(self):
        undated = wager("ml pittsburgh", 451, -115, event_date=None)
        self.assertEqual(find_sheet_duplicates([undated], self.existing), [2])

    def test_missing_stake_or_odds_is_never_a_duplicate(self):
        self.assertEqual(find_sheet_duplicates(
            [SheetWager(event_date="10/17/26", book=None, selection="ml pittsburgh",
                        stake=None, odds=-115)], self.existing), [None])

    def test_future_dated_rows_are_inside_the_window(self):
        rows = [sheet_row(date_serial(date(2026, 12, 1)), "championship thunder", 500, 450)]
        existing = recent_sheet_bets(rows, TODAY)
        self.assertEqual(find_sheet_duplicates(
            [wager("championship thunder", 500, 450, event_date="12/1/26")], existing), [1])


class SheetDuplicateCoverageTests(unittest.TestCase):
    def test_the_same_pick_at_another_sportsbook_is_a_new_bet(self):
        rows = [sheet_row(date_serial(TODAY), "ml kansas", 2000, -110, book="XYZ-CZR")]
        existing = recent_sheet_bets(rows, TODAY)
        self.assertEqual(find_sheet_duplicates(
            [wager("ml kansas", book_name="FanDuel (FD)")], existing), [None])
        self.assertEqual(find_sheet_duplicates(
            [wager("ml kansas", book_name="Caesars (CZR)")], existing), [1])
        # Book not typed yet, or not identified on the slip: other stats decide.
        self.assertEqual(find_sheet_duplicates([wager("ml kansas")], existing), [1])

    def test_a_resent_undated_slip_is_caught(self):
        rows = [sheet_row("", "iowa cfp, wemby mvp", 350, 1310, book="")]
        existing = recent_sheet_bets(rows, TODAY)
        self.assertEqual(find_sheet_duplicates(
            [wager("iowa cfp, wemby mvp", 350, 1310, event_date=None)], existing), [1])

    def test_a_resent_old_slip_is_caught_on_its_own_date(self):
        old = date_serial(date(2026, 9, 1))
        rows = [sheet_row(old, "ml pittsburgh", 451, -115)]
        self.assertEqual(recent_sheet_bets(rows, TODAY), [])
        existing = recent_sheet_bets(rows, TODAY, also_dates={old})
        self.assertEqual(find_sheet_duplicates(
            [wager("ml pittsburgh", 451, -115, event_date="9/1/26")], existing), [1])


class BatchDuplicateTests(unittest.TestCase):
    def test_same_pick_at_two_books_in_one_upload_is_two_bets(self):
        kept, repeats = collapse_batch_duplicates([
            wager("ml kansas", book_name="DraftKings (DK)"),
            wager("ml kansas", book_name="FanDuel (FD)"),
        ])
        self.assertEqual((len(kept), len(repeats)), (2, 0))

    def test_same_card_in_two_screenshots_is_written_once(self):
        first = wager("ml kansas", notes={"event_date": "date not visible"}, event_date=None)
        second = wager("ml kansas", grade="Y")
        kept, repeats = collapse_batch_duplicates([first, second])
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(repeats), 1)
        self.assertEqual(kept[0].event_date, "10/17/26")
        self.assertEqual(kept[0].grade.value, "Y")

    def test_distinct_bets_are_all_kept(self):
        kept, repeats = collapse_batch_duplicates([
            wager("ml kansas"), wager("ml kansas", stake=1000), wager("ml texas"),
        ])
        self.assertEqual(len(kept), 3)
        self.assertEqual(repeats, [])


if __name__ == "__main__":
    unittest.main()
