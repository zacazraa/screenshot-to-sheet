import contextlib
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from slipbot.models import SheetWager, TargetField, WagerGrade
from slipbot.sheets import (
    BONUS_NOTE,
    GoogleSheetsWriter,
    NoSafeRows,
    SheetError,
    build_write_requests,
    excel_serial,
    find_existing_empty_block,
    find_safe_row,
    find_safe_rows,
)


class _Request:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return self.result() if callable(self.result) else self.result


class _FakeSpreadsheets:
    def __init__(self):
        self.cells = {}
        self.notes = {}
        self.batch_calls = []
        self.batch_failures_after_apply = []
        self.row_read_failures = []
        self.rows = [
            ["", "", "", "", "", "", "", "k", "", ""],
            ["7/29/26", "QRS-DK", "", "", "", "", "", "P", "", ""],
            [],
            [],
        ]

    def values(self):
        return self

    def get(self, **kwargs):
        requested_range = kwargs.get("range")
        if requested_range:
            if requested_range.endswith("!A1:Z20"):
                return _Request({"values": [["", "Date", "Book", "Selection", "Notes",
                                             "Stake", "Odds", "Fair", "Result", "Potential",
                                             "Net", "", "Partner", "Risk"]]})
            if requested_range.endswith("!B:N"):
                def read_rows():
                    if self.row_read_failures:
                        raise self.row_read_failures.pop(0)
                    return {"values": self.rows}

                return _Request(read_rows)
            if requested_range == "'Ranges'!A2:A65":
                return _Request({"values": [["Ant"], ["Flup"], ["MOTV"]]})
            row_number = int(requested_range.split("!B", 1)[1].split(":", 1)[0])
            values = [self.cells.get((row_number, column), "") for column in range(1, 14)]
            return _Request({"values": [values]})
        return _Request(
            {
                "sheets": [
                    {
                        "properties": {
                            "title": "Sam Wagers",
                            "sheetId": 99,
                            "gridProperties": {"rowCount": 100},
                        }
                    }
                ]
            }
        )

    def batchGet(self, **kwargs):
        return _Request(lambda: {"valueRanges": [
            self.get(range=value).execute() for value in kwargs["ranges"]
        ]})

    def batchUpdate(self, **kwargs):
        self.batch_calls.append(kwargs["body"])

        def apply():
            for request in kwargs["body"]["requests"]:
                update = request["updateCells"]
                row = update["range"]["startRowIndex"] + 1
                column = update["range"]["startColumnIndex"]
                cell = update["rows"][0]["values"][0]
                extended = cell["userEnteredValue"]
                self.cells[(row, column)] = next(iter(extended.values()))
                if "note" in cell:
                    self.notes[(row, column)] = cell["note"]
            if self.batch_failures_after_apply:
                raise self.batch_failures_after_apply.pop(0)
            return {}

        return _Request(apply)


class _FakeService:
    def __init__(self):
        self.api = _FakeSpreadsheets()

    def spreadsheets(self):
        return self.api


class RowSelectionTests(unittest.TestCase):
    def test_capacity_fallback_preserves_preparations_and_reservations(self):
        rows = [['', '', 'existing bet'], [], ['9/14/26', 'prepared book'],
                [], [], [], [], ['9/13/26']]
        self.assertEqual(find_existing_empty_block(rows, 2, 8, {4}), [5, 6])

    def test_capacity_fallback_does_not_backfill_wagers_or_cross_dividers(self):
        rows = [[], [], ['', '', 'existing bet'], [],
                ['', '', '', '', '', '', '', 'k'], [], [], ['9/13/26']]
        self.assertEqual(find_existing_empty_block(rows, 2, 8, set()), [6, 7])
        rows[6] = ['', '', '', '', '', '', '', 'Y']
        self.assertEqual(find_existing_empty_block(rows, 2, 8, set()), [])

    def test_skips_prepared_rows_after_latest_divider(self):
        # B:K
        rows = [
            ["7/28/26", "QRS-CZR", "old bet", "", 10, -110, "", "Y", "", ""],
            ["", "", "", "", "", "", "", "k", "k", "k"],
            ["7/29/26", "QRS-CZR", "", "", "", "", "", "P", "", ""],
            ["7/29/26", "VTO-FD", "", "", "", "", "", "P", "", ""],
            ["", "", "", "", "", "", "", "P", "", ""],
        ]
        self.assertEqual(find_safe_row(rows), 5)

    def test_ignores_blank_gaps_before_last_prepared_row(self):
        rows = [
            ["", "", "", "", "", "", "", "k", "", ""],
            ["7/29/26", "QRS-DK", "", "", "", "", "", "P", "", ""],
            ["", "", "", "", "", "", "", "P", "", ""],
            ["7/29/26", "VTO-FD", "", "", "", "", "", "P", "", ""],
            ["", "", "", "", "", "", "", "P", "", ""],
        ]
        self.assertEqual(find_safe_row(rows), 5)

    def test_appends_after_returned_values_when_no_trailing_row(self):
        rows = [
            ["", "", "", "", "", "", "", "k", "", ""],
            ["7/29/26", "QRS-DK", "bet", "", 10, -110, "", "P", "", ""],
        ]
        self.assertEqual(find_safe_row(rows), 3)

    def test_partner_columns_are_considered_when_selecting_a_safe_row(self):
        rows = [
            ["", "", "", "", "", "", "", "k", "", "", "", "", ""],
            ["", "", "", "", "", "", "", "P", "", "", "", "Ant", 500],
            ["", "", "", "", "", "", "", "P", "", "", "", "", ""],
        ]
        self.assertEqual(find_safe_row(rows), 3)

    def test_reserves_consecutive_rows_after_all_prepared_rows(self):
        rows = [
            ["", "", "", "", "", "", "", "k", "", ""],
            ["7/29/26", "QRS-DK", "", "", "", "", "", "P", "", ""],
            ["", "", "", "", "", "", "", "P", "", ""],
            [],
            [],
        ]
        self.assertEqual(find_safe_rows(rows, 3), [3, 4, 5])


class WriteRequestTests(unittest.TestCase):
    def test_no_capacity_never_plans_or_writes_a_partial_batch(self):
        service = _FakeService()
        service.api.rows = [['', '', 'existing wager'] for _ in range(99)] + [[]]
        writer = GoogleSheetsWriter(service, 'spreadsheet', 'Sam Wagers')
        wager = SheetWager(event_date=None, book=None, selection='ml titans',
                           stake=2000, odds=125)
        plans = []
        with self.assertRaisesRegex(NoSafeRows, 'needs 4 consecutive empty wager rows'):
            writer._write_many_sync([wager] * 4, lambda rows, written: plans.append(rows))
        self.assertEqual(plans, [])
        self.assertEqual(service.api.batch_calls, [])

    def test_trailing_date_does_not_hide_existing_empty_rows(self):
        service = _FakeService()
        service.api.rows = [[] for _ in range(100)]
        service.api.rows[2] = [46278, 'VTO-CZR', 'existing bet', '', 2000, 125]
        service.api.rows[99] = [46277]
        writer = GoogleSheetsWriter(service, 'spreadsheet', 'Sam Wagers')
        wager = SheetWager(event_date=None, book=None, selection='ml titans',
                           stake=2000, odds=125)
        planned = []
        rows = writer._write_many_sync([wager] * 4, lambda rows, written: planned.append(rows)).rows
        self.assertEqual(rows, [4, 5, 6, 7])
        self.assertEqual(planned, [[4, 5, 6, 7]])
        self.assertEqual(service.api.rows[99], [46277])

    def test_transient_broken_pipe_is_retried_before_allocating_rows(self):
        service = _FakeService()
        service.api.row_read_failures = [BrokenPipeError(32, "Broken pipe")]
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")

        with patch.object(GoogleSheetsWriter, "RETRY_DELAYS_SECONDS", (0, 0, 0)):
            rows = writer._read_rows()

        for actual, expected in zip(rows, service.api.rows, strict=True):
            self.assertEqual(actual[:len(expected)], expected)
            self.assertTrue(all(value == "" for value in actual[len(expected):]))
        self.assertEqual(service.api.row_read_failures, [])

    def test_dropped_connections_and_dns_failures_are_retried(self):
        import http.client
        import socket

        import httplib2

        for failure in (http.client.RemoteDisconnected("closed"),
                        socket.gaierror(8, "nodename nor servname"),
                        httplib2.ServerNotFoundError("sheets.googleapis.com")):
            with self.subTest(type(failure).__name__):
                service = _FakeService()
                service.api.row_read_failures = [failure]
                writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
                with patch.object(GoogleSheetsWriter, "RETRY_DELAYS_SECONDS", (0, 0, 0)):
                    writer._read_rows()
                self.assertEqual(service.api.row_read_failures, [])

    def test_a_bet_typed_into_the_planned_row_is_never_overwritten(self):
        service = _FakeService()
        api = service.api
        original = api.get
        owner_row = ["10/17/26", "XYZ-FD", "ml yankees", "", 500, 120, "", "Y"]

        def get(**kwargs):
            request = original(**kwargs)
            if kwargs.get("range", "").endswith("!B:N") and not getattr(api, "typed", False):
                snapshot = [list(row) for row in api.rows]
                api.typed = True
                # The owner commits a bet in row 3 right after the bot's full read.
                api.rows[2] = owner_row
                for column, value in enumerate(owner_row, 1):
                    api.cells[(3, column)] = value
                return _Request({"values": snapshot})
            return request

        api.get = get
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        wager = SheetWager(event_date=None, book=None, selection="ml kansas",
                           stake=2000, odds=-110)
        with patch.object(GoogleSheetsWriter, "RETRY_DELAYS_SECONDS", (0, 0, 0)):
            result = writer._write_many_sync([wager], None)
        self.assertEqual(result.rows, [4])
        self.assertEqual(api.cells[(3, 3)], "ml yankees")
        self.assertEqual(api.cells[(4, 3)], "ml kansas")

    def test_same_bet_under_another_book_is_written_with_a_pointer(self):
        service = _FakeService()
        service.api.rows.append([excel_serial("10/17/26"), "ZAC-FD", "ml duke", "", 500, 330,
                                 "", "P"])
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        writer.today = lambda: date(2026, 10, 17)
        wager = SheetWager(event_date="10/17/26", book=None, selection="ml duke",
                           stake=500, odds=330, book_name="DraftKings (DK)")
        planned = []
        result = writer._write_many_sync([wager], lambda rows, written: planned.append(written))
        self.assertEqual(len(result.rows), 1)
        self.assertIs(planned[0][0], wager)
        self.assertIn("same bet as row 5 at another book", wager.notes["selection"])

    def test_a_later_check_accepts_the_owners_prefix_and_grade(self):
        service = _FakeService()
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        wager = SheetWager(event_date="10/17/26", book=None, selection="ml kansas",
                           stake=2000, odds=-110)
        row = [excel_serial("10/17/26"), "XYZ-CZR", "ml kansas", "", 2000, -110, "", "Y"]
        writer._verify_values(3, wager, row, owner_may_have_edited=True)
        with self.assertRaises(SheetError):
            writer._verify_values(3, wager, [*row[:4], 500, *row[5:]],
                                  owner_may_have_edited=True)

    def test_unknown_batch_write_outcome_retries_same_rows_without_duplicates(self):
        service = _FakeService()
        service.api.batch_failures_after_apply = [BrokenPipeError(32, "Broken pipe")]
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        wager = SheetWager(
            event_date="8/3/26",
            book="QRS-FAN",
            selection="2.5 tempo",
            stake=Decimal("500"),
            odds=130,
        )

        with patch.object(GoogleSheetsWriter, "RETRY_DELAYS_SECONDS", (0, 0, 0)):
            rows = writer._write_many_sync([wager], None).rows

        self.assertEqual(rows, [3])
        self.assertEqual(len(service.api.batch_calls), 2)
        self.assertEqual(service.api.cells[(3, 3)], "2.5 tempo")

    def test_writes_only_five_columns(self):
        wager = SheetWager(
            event_date="7/29/26",
            book="QRS-CZR",
            selection="ML Yankees",
            stake=Decimal("25.50"),
            odds=-110,
            uncertain_fields={TargetField.BOOK},
        )
        requests = build_write_requests(99, 100, wager)
        self.assertEqual(len(requests), 5)
        columns = {request["updateCells"]["range"]["startColumnIndex"] for request in requests}
        self.assertEqual(columns, {1, 2, 3, 5, 6})
        book_cell = requests[1]["updateCells"]["rows"][0]["values"][0]
        self.assertNotIn("userEnteredFormat", book_cell)

    def test_new_settled_wager_is_added_with_result_in_same_write(self):
        wager = SheetWager(
            event_date="7/28/26",
            book="QRS-CZR",
            selection="-17.5 lynx",
            stake=Decimal("2000"),
            odds=-115,
            grade=WagerGrade.LOST,
        )

        requests = build_write_requests(99, 100, wager)

        values_by_column = {
            request["updateCells"]["range"]["startColumnIndex"]: request["updateCells"]["rows"][0][
                "values"
            ][0]["userEnteredValue"]
            for request in requests
        }
        self.assertEqual(values_by_column[8], {"stringValue": "N"})

    def test_date_serial(self):
        self.assertEqual(excel_serial("7/29/26"), 46232.0)

    def test_uncertain_fields_never_apply_bot_highlighting(self):
        wager = SheetWager(
            event_date="7/29/26",
            book=None,
            selection="ML Yankees",
            stake=Decimal("10"),
            odds=-110,
            uncertain_fields=set(TargetField),
        )
        requests = build_write_requests(99, 100, wager)
        for request in requests:
            update = request["updateCells"]
            cell = update["rows"][0]["values"][0]
            self.assertEqual(update["fields"], "userEnteredValue")
            self.assertNotIn("userEnteredFormat", cell)

    def test_batch_write_is_atomic_and_only_targets_approved_columns(self):
        service = _FakeService()
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        wagers = [
            SheetWager(
                event_date="7/29/26",
                book="QRS-DK",
                selection="ML Yankees",
                stake=Decimal("10"),
                odds=-110,
            ),
            SheetWager(
                event_date="7/29/26",
                book="QRS-FD",
                selection="o8.5 Yankees/Red Sox",
                stake=Decimal("20"),
                odds=105,
            ),
        ]
        rows = writer._write_many_sync(wagers, None).rows
        self.assertEqual(rows, [3, 4])
        self.assertEqual(len(service.api.batch_calls), 1)
        requests = service.api.batch_calls[0]["requests"]
        self.assertEqual(len(requests), 10)
        columns = {request["updateCells"]["range"]["startColumnIndex"] for request in requests}
        self.assertEqual(columns, {1, 2, 3, 5, 6})

    def test_replace_many_updates_known_row_without_allocating_a_new_one(self):
        service = _FakeService()
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        wager = SheetWager(
            event_date="8/2/26",
            book="QRS-CZR",
            selection="ml orioles",
            stake=Decimal("2000"),
            odds=125,
        )

        writer._replace_many_sync([2], [wager])

        self.assertEqual(len(service.api.batch_calls), 1)
        self.assertEqual(service.api.cells[(2, 3)], "ml orioles")

    def test_a_written_grade_is_verified_like_every_other_written_cell(self):
        # Single-pass grading makes Result load-bearing sheet data. If the
        # write silently lands wrong, verification must catch it.
        service = _FakeService()
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        wager = SheetWager(
            event_date="7/29/26",
            book="QRS-DK",
            selection="ml yankees",
            stake=Decimal("10"),
            odds=-110,
            grade=WagerGrade.WON,
        )
        writer._write_many_sync([wager], None)
        written_row = service.api.batch_calls[0]["requests"][0]["updateCells"]["range"][
            "startRowIndex"
        ]

        # Corrupt the Result cell behind the writer's back; _verify must notice.
        service.api.cells[(written_row + 1, 8)] = "N"

        with self.assertRaises(SheetError):
            writer._verify(written_row + 1, wager)

    def test_blank_book_carries_the_detected_sportsbook_as_a_cell_note(self):
        wager = SheetWager(event_date="7/29/26", book=None, selection="ml yankees",
                           stake=Decimal("100"), odds=-110, book_name="Caesars (CZR)")
        requests = build_write_requests(99, 100, wager)
        book = next(r["updateCells"] for r in requests
                    if r["updateCells"]["range"]["startColumnIndex"] == 2)
        self.assertEqual(book["rows"][0]["values"][0]["userEnteredValue"], {"stringValue": ""})
        self.assertEqual(book["rows"][0]["values"][0]["note"], "Caesars (CZR)")
        self.assertEqual(book["fields"], "userEnteredValue,note")

    def test_review_notes_attach_to_their_own_cells(self):
        wager = SheetWager(event_date="7/29/26", book=None, selection="5-leg parlay: ml a, ml b",
                           stake=Decimal("100"), odds=None,
                           notes={"selection": "only 2 of 5 legs readable",
                                  "odds": "odds not visible"})
        requests = build_write_requests(99, 100, wager)
        notes = {r["updateCells"]["range"]["startColumnIndex"]:
                 r["updateCells"]["rows"][0]["values"][0].get("note") for r in requests}
        self.assertEqual(notes[3], "only 2 of 5 legs readable")
        self.assertEqual(notes[6], "odds not visible")
        self.assertIsNone(notes[1])

    def test_bonus_bet_writes_bonus_in_notes_column(self):
        wager = SheetWager(event_date="7/29/26", book=None, selection="ml yankees",
                           stake=Decimal("50"), odds=150, is_bonus=True)
        requests = build_write_requests(99, 100, wager)
        notes_cell = next(r["updateCells"] for r in requests
                          if r["updateCells"]["range"]["startColumnIndex"] == 4)
        self.assertEqual(notes_cell["rows"][0]["values"][0]["userEnteredValue"],
                         {"stringValue": BONUS_NOTE})

    def test_bonus_note_is_verified(self):
        service = _FakeService()
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        wager = SheetWager(event_date="7/29/26", book=None, selection="ml yankees",
                           stake=Decimal("50"), odds=150, is_bonus=True)
        rows = writer._write_many_sync([wager], None).rows
        self.assertEqual(service.api.cells[(rows[0], 4)], "BONUS")
        service.api.cells[(rows[0], 4)] = ""
        with self.assertRaises(SheetError):
            writer._verify(rows[0], wager)

    def test_bet_already_in_the_sheet_is_skipped_and_reported(self):
        service = _FakeService()
        service.api.rows = [
            ["", "", "", "", "", "", "", "k", "", ""],
            [46312, "ZAC-FD", "ML Kansas", "", 2000, -110, "", "P", "", ""],
            [],
            [],
        ]
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        writer.today = lambda: date(2026, 10, 17)
        duplicate = SheetWager(event_date="10/17/26", book=None, selection="ml kansas",
                               stake=Decimal("2000"), odds=-110)
        new = SheetWager(event_date="10/17/26", book=None, selection="ml kansas state",
                         stake=Decimal("2000"), odds=-110)
        result = writer._write_many_sync([duplicate, new], None)
        self.assertEqual(result.duplicates, [(duplicate, 2)])
        self.assertEqual(result.written, [new])
        self.assertEqual(result.rows, [3])
        self.assertEqual(service.api.cells[(3, 3)], "ml kansas state")

    def test_all_duplicates_write_nothing(self):
        service = _FakeService()
        service.api.rows = [[46312, "", "ml kansas", "", 2000, -110, "", "Y"], [], []]
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        writer.today = lambda: date(2026, 10, 17)
        wager = SheetWager(event_date="10/17/26", book=None, selection="ml kansas",
                           stake=Decimal("2000"), odds=-110, grade=WagerGrade.WON)
        plans = []
        result = writer._write_many_sync([wager], lambda rows, written: plans.append(rows))
        self.assertEqual(result.rows, [])
        self.assertEqual(result.duplicates, [(wager, 1)])
        self.assertEqual(plans, [])
        self.assertEqual(service.api.batch_calls, [])

    def test_unconfirmed_planned_write_counts_as_existing(self):
        service = _FakeService()
        writer = GoogleSheetsWriter(service, "spreadsheet", "Sam Wagers")
        writer.today = lambda: date(2026, 10, 17)
        wager = SheetWager(event_date="10/17/26", book=None, selection="ml kansas",
                           stake=Decimal("2000"), odds=-110)
        writer.planned_wagers = lambda: [(40, wager)]
        result = writer._write_many_sync([wager.model_copy()], None)
        self.assertEqual(result.rows, [])
        self.assertEqual(result.duplicates[0][1], 40)

    def test_minus_batch_writes_fair_odds_to_column_h(self):
        wager = SheetWager(
            event_date="7/29/26",
            book="QRS-DK",
            selection="ML Yankees",
            stake=Decimal("100"),
            odds=-110,
            fair_odds=103,
        )
        requests = build_write_requests(99, 100, wager)
        columns = {request["updateCells"]["range"]["startColumnIndex"] for request in requests}
        self.assertEqual(columns, {1, 2, 3, 5, 6, 7})
        fair_request = next(
            request
            for request in requests
            if request["updateCells"]["range"]["startColumnIndex"] == 7
        )
        self.assertEqual(
            fair_request["updateCells"]["rows"][0]["values"][0]["userEnteredValue"],
            {"numberValue": 103.0},
        )

    def test_fair_column_is_considered_when_selecting_a_safe_row(self):
        rows = [
            ["", "", "", "", "", "", "", "k", "", "", "", "", ""],
            ["", "", "", "", "", "", 103, "P", "", "", "", "", ""],
            ["", "", "", "", "", "", "", "P", "", "", "", "", ""],
        ]
        self.assertEqual(find_safe_row(rows), 3)


if __name__ == "__main__":
    unittest.main()


class _RearrangedSpreadsheets(_FakeSpreadsheets):
    """Actual October layout; formula results exist in otherwise empty rows."""
    def __init__(self):
        super().__init__()
        self.headers = ['Date', 'Book', 'Selection', 'Stake', 'Odds', 'Fair',
                        'Result', 'Potential', 'Net', 'Notes', 'Partner', 'Risk', 'Net']
        self.actual_rows = [[''] * 6 + ['P', '', 0] for _ in range(100)]
        self.actual_rows[0] = self.headers
        self.actual_rows[9] = [46200, 'XYZ-FAN', 'ml pirates', 3000, -165, -150, 'P', 1800, 0]
        # Prior writer used the obsolete column layout. Preserve that entry.
        self.actual_rows[99] = ['', '', '', 'ml louisville, ml byu', '', 3000, -330, -259]
        self.cells = {(i + 1, j): v for i, row in enumerate(self.actual_rows)
                      for j, v in enumerate(row)}

    def get(self, **kwargs):
        requested_range = kwargs.get('range')
        if not requested_range:
            return super().get(**kwargs)
        if requested_range.endswith('!A1:Z20'):
            return _Request({'values': [self.headers]})
        import re
        match = re.search(r'!([A-Z]+)(\d*):([A-Z]+)(\d*)$', requested_range)
        assert match, requested_range
        start_column, start_row, end_column, end_row = match.groups()
        first, last = ord(start_column) - 65, ord(end_column) - 65
        begin, end = int(start_row or 1), int(end_row or 100)
        return _Request(lambda: {'values': [
            [self.cells.get((r, c), '') for c in range(first, last + 1)]
            for r in range(begin, end + 1)
        ]})


class HeaderLayoutTests(unittest.TestCase):
    def test_real_layout_uses_empty_rows_and_correct_columns(self):
        service = _FakeService()
        service.api = _RearrangedSpreadsheets()
        original = dict(service.api.cells)
        writer = GoogleSheetsWriter(service, 'spreadsheet', 'Sam Wagers')
        writer.today = lambda: date(2026, 10, 17)
        wager = SheetWager(event_date='10/10/26', book=None, selection='ml pirates',
                           stake=3000, odds=-165, fair_odds=-150, grade='Y',
                           book_name='Fanatics (FAN)', is_bonus=True)
        rows = writer._write_many_sync([wager] * 9, None).rows
        self.assertEqual(rows, list(range(11, 20)))
        self.assertEqual(service.api.cells[(11, 0)], excel_serial('10/10/26'))
        self.assertEqual(service.api.cells[(11, 2)], 'ml pirates')
        self.assertEqual(service.api.cells[(11, 3)], 3000)
        self.assertEqual(service.api.cells[(11, 4)], -165)
        self.assertEqual(service.api.cells[(11, 5)], -150)
        self.assertEqual(service.api.cells[(11, 6)], 'Y')
        self.assertEqual(service.api.cells[(11, 1)], '')
        self.assertEqual(service.api.notes[(11, 1)], 'Fanatics (FAN)')
        self.assertEqual(service.api.cells[(11, 9)], 'BONUS')
        for (row, column), value in original.items():
            if row <= 10 or row == 100 or column in (7, 8, 10, 11, 12):
                self.assertEqual(service.api.cells[(row, column)], value)

    def test_unknown_headers_stop_before_any_write(self):
        service = _FakeService()
        service.api = _RearrangedSpreadsheets()
        service.api.headers[4] = 'Other price'
        writer = GoogleSheetsWriter(service, 'spreadsheet', 'Sam Wagers')
        wager = SheetWager(event_date=None, book=None, selection='ml pirates',
                           stake=3000, odds=-165)
        with self.assertRaisesRegex(SheetError, 'headers'):
            writer._write_many_sync([wager], None)
        self.assertEqual(service.api.batch_calls, [])


    def test_notes_and_settled_status_are_not_empty_inputs(self):
        for column, value in [(9, "manual note"), (6, "Y")]:
            with self.subTest(column=column):
                service = _FakeService()
                service.api = _RearrangedSpreadsheets()
                service.api.cells[(11, column)] = value
                writer = GoogleSheetsWriter(service, 'spreadsheet', 'Sam Wagers')
                wager = SheetWager(event_date=None, book=None, selection='ml pirates',
                                   stake=3000, odds=-165)
                self.assertEqual(writer._write_many_sync([wager], None).rows, [12])
                self.assertEqual(service.api.cells[(11, column)], value)

    def test_columns_changed_during_planning_are_planned_again(self):
        service = _FakeService()
        service.api = _RearrangedSpreadsheets()
        original_get = service.api.get
        reads = 0

        def get(**kwargs):
            nonlocal reads
            if kwargs.get('range', '').endswith('!A1:Z20'):
                reads += 1
                if reads == 2:
                    service.api.headers[3], service.api.headers[4] = (
                        service.api.headers[4], service.api.headers[3])
            return original_get(**kwargs)

        service.api.get = get
        writer = GoogleSheetsWriter(service, 'spreadsheet', 'Sam Wagers')
        wager = SheetWager(event_date=None, book=None, selection='ml pirates',
                           stake=3000, odds=-165)
        plans = []
        # The rearranged fake has no room under the new layout.
        with self.assertLogs("slipbot.sheets", "WARNING") as logs, \
                contextlib.suppress(SheetError):
            writer._write_many_sync([wager], lambda rows, written: plans.append(rows))
        # The old plan was abandoned before anything was recorded or written.
        self.assertIn("column layout changed", logs.output[0])
