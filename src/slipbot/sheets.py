from __future__ import annotations

import asyncio
import errno
import http.client
import logging
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import google.auth.exceptions
import httplib2
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from .duplicates import (
    find_sheet_duplicates,
    planned_bet,
    recent_sheet_bets,
    wager_date_serial,
    with_selection_note,
)
from .models import SheetWager, TargetField

TARGET_COLUMNS = {
    TargetField.DATE: 1,  # B, zero based
    TargetField.BOOK: 2,  # C
    TargetField.SELECTION: 3,  # D
    TargetField.STAKE: 5,  # F
    TargetField.ODDS: 6,  # G
}
NOTES_COLUMN = 4  # canonical Notes position
FAIR_COLUMN = 7  # H, zero based
RESULT_COLUMN = 8  # I, zero based
BONUS_NOTE = "BONUS"
LOGGER = logging.getLogger(__name__)


# Network failures that say nothing about the request itself: dropped or reset
# connections, DNS hiccups, TLS errors and token-refresh transport failures.
_TRANSIENT_TRANSPORT_ERRORS = (
    TimeoutError,
    ConnectionError,
    socket.gaierror,
    ssl.SSLError,
    http.client.HTTPException,
    httplib2.HttpLib2Error,
    google.auth.exceptions.TransportError,
)


class SheetError(RuntimeError):
    pass


class TransientSheetError(SheetError):
    """Google Sheets stayed unavailable after bounded immediate retries."""


class SheetConflict(SheetError):
    """A planned row is occupied by data that this batch does not own."""


class SheetSetupError(SheetError):
    """The sheet itself needs fixing (layout, capacity); retrying cannot help."""


class NoSafeRows(SheetSetupError):
    pass


class _RowsTaken(SheetError):
    """Someone typed into the planned rows before the write; plan again."""


class SheetsService(Protocol):
    def spreadsheets(self) -> Any: ...


@dataclass(frozen=True)
class RowSnapshot:
    row_number: int
    values: list[Any]

    def value_at_sheet_column(self, zero_based_column: int) -> Any:
        range_start_column = 1  # B
        index = zero_based_column - range_start_column
        if index < 0 or index >= len(self.values):
            return ""
        return self.values[index]


def _blank(value: Any) -> bool:
    return value is None or str(value).strip() == ""


# Canonical B:N positions are used by planning and verification. Physical
# columns are resolved from the live table headers for every operation.
HEADER_COLUMNS = {
    1: "date", 2: "book", 3: "selection", 4: "notes", 5: "stake",
    6: "odds", 7: "fair", 8: "result", 9: "potential", 10: "net",
    12: "partner", 13: "risk",
}


OPTIONAL_HEADERS = {"partner", "risk"}


def resolve_column_layout(header_rows: list[list[Any]]) -> dict[int, int]:
    for row in header_rows:
        labels = [str(value).strip().casefold() for value in row]
        if not all(label in labels for label in ("date", "selection", "stake", "odds", "result")):
            continue
        # Net appears twice in the template; only the first is the wager net.
        # Partner and Risk are read when present but the bot never needs them.
        required = [label for label in HEADER_COLUMNS.values()
                    if label not in {"net", *OPTIONAL_HEADERS}]
        missing = [label for label in required if labels.count(label) == 0]
        repeated = [label for label in HEADER_COLUMNS.values()
                    if label != "net" and labels.count(label) > 1]
        if missing or repeated or "net" not in labels:
            problems = [*(f"{label} missing" for label in missing),
                        *(f"{label} appears twice" for label in repeated)]
            if "net" not in labels:
                problems.append("net missing")
            raise SheetSetupError(
                "Wager column headers changed (" + ", ".join(problems) + "); "
                "fix the header row in Zac Wagers.")
        return {column: labels.index(label) for column, label in HEADER_COLUMNS.items()
                if label in labels}
    raise SheetSetupError("Wager column headers not found; Date, Book, Selection, Stake, "
                          "Odds, Fair, Result and Notes headers are required.")


def _column_letter(index: int) -> str:
    return chr(ord("A") + index)  # Header discovery is explicitly bounded to A:Z.


def _misaligned_preparation(row: list[Any]) -> bool:
    """Protect a malformed old-layout entry without treating it as a valid tail.

    A text selection sitting in Stake with a numeric Result cannot be a wager
    in the detected layout. It stays occupied, but must not strand clean rows.
    """
    cells = [*row, *([""] * max(0, 13 - len(row)))]
    if any(not _blank(cells[p]) for p in (0, 1, 2, 3, 5, 11, 12)):
        return False
    if _blank(cells[4]) or not isinstance(cells[7], (int, float)):
        return False
    try:
        Decimal(str(cells[4]))
    except InvalidOperation:
        return True
    return False


def find_safe_row(rows: list[list[Any]], start_row: int = 1) -> int:
    """Find the first completely open B/C/D/F/G row after all prepared rows.

    `rows` represents B:N beginning at `start_row`.
    A divider is any row with literal `k` in I, J, or K (indices 7, 8, 9 relative to B).
    """
    last_divider_index = -1
    for index, row in enumerate(rows):
        divider_cells = [row[position] if position < len(row) else "" for position in (7, 8, 9)]
        if any(str(value).strip().lower() == "k" for value in divider_cells):
            last_divider_index = index

    target_positions = (0, 1, 2, 3, 4, 5, 6, 11, 12)  # B,C,D,F,G,H,M,N relative to B
    last_occupied_index = last_divider_index
    for index in range(last_divider_index + 1, len(rows)):
        row = rows[index]
        grade = str(row[7]).strip().upper() if len(row) > 7 else ""
        if not _misaligned_preparation(row) and (
            grade not in {"", "P"} or any(
                not _blank(row[position] if position < len(row) else "")
                for position in target_positions
            )
        ):
            last_occupied_index = index

    candidate = last_occupied_index + 1
    while candidate < len(rows):
        row = rows[candidate]
        if all(
            _blank(row[position] if position < len(row) else "") for position in target_positions
        ) and (len(row) <= 7 or str(row[7]).strip().upper() in {"", "P"}):
            return start_row + candidate
        candidate += 1
    return start_row + len(rows)


_OPEN_POSITIONS = (0, 1, 2, 3, 4, 5, 6, 11, 12)


def row_is_open(row: list[Any]) -> bool:
    """No bet, preparation, divider or grade: the bot may write here."""
    return all(
        _blank(row[position] if position < len(row) else "") for position in _OPEN_POSITIONS
    ) and (len(row) <= 7 or str(row[7]).strip().upper() in {"", "P"}) and not any(
        str(row[position]).strip().lower() == "k" for position in (8, 9) if position < len(row)
    )


def find_safe_rows(rows: list[list[Any]], count: int, start_row: int = 1,
                   excluded_rows: set[int] | None = None) -> list[int]:
    if count <= 0:
        return []
    first = find_safe_row(rows, start_row)
    target_positions = (0, 1, 2, 3, 4, 5, 6, 11, 12)
    selected: list[int] = []
    candidate = first
    while len(selected) < count:
        index = candidate - start_row
        row = rows[index] if 0 <= index < len(rows) else []
        if candidate not in (excluded_rows or set()) and all(
            _blank(row[position] if position < len(row) else "") for position in target_positions
        ) and (len(row) <= 7 or str(row[7]).strip().upper() in {"", "P"}):
            selected.append(candidate)
        candidate += 1
    return selected


def find_existing_empty_block(
    rows: list[list[Any]], count: int, capacity: int, excluded_rows: set[int],
) -> list[int]:
    """Capacity fallback: use a clean block after the last wager or divider.

    Date/book-only preparations remain untouched, but cannot hide thousands of
    empty rows before them. Never backfill holes among actual wagers.
    """
    if count <= 0:
        return []
    last_wager = -1
    for index, row in enumerate(rows[:capacity]):
        cells = [*row, *([""] * max(0, 13 - len(row)))]
        if _misaligned_preparation(row):
            continue
        if (any(not _blank(cells[p]) for p in (2, 3, 4, 5, 6, 11, 12))
                or any(str(cells[p]).strip().upper() == "K" for p in (7, 8, 9))
                or str(cells[7]).strip().upper() not in {"", "P"}):
            last_wager = index
    selected: list[int] = []
    for index in range(last_wager + 1, capacity):
        row = rows[index] if index < len(rows) else []
        clear_inputs = all(_blank(row[p] if p < len(row) else "")
                           for p in (0, 1, 2, 3, 4, 5, 6, 11, 12))
        pending = len(row) <= 7 or str(row[7]).strip().upper() in {"", "P"}
        if index + 1 not in excluded_rows and clear_inputs and pending:
            selected.append(index + 1)
            if len(selected) == count:
                return selected
        else:
            selected = []
    return []


def excel_serial(date_text: str) -> float:
    value = datetime.strptime(date_text, "%m/%d/%y")
    epoch = datetime(1899, 12, 30)
    return float((value - epoch).days)


def _extended_value(value: str | int | float | Decimal | None, field: TargetField) -> dict:
    if value is None:
        return {"stringValue": ""}
    if field == TargetField.DATE:
        return {"numberValue": excel_serial(str(value))}
    if field in {TargetField.STAKE, TargetField.ODDS}:
        return {"numberValue": float(value)}
    return {"stringValue": str(value)}


def _cell_request(sheet_id: int, row_number: int, column: int, value: dict,
                  note: str | None = None) -> dict:
    cell: dict = {"userEnteredValue": value}
    fields = "userEnteredValue"
    if note:
        cell["note"] = note
        fields += ",note"
    return {
        "updateCells": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": row_number - 1,
                "endRowIndex": row_number,
                "startColumnIndex": column,
                "endColumnIndex": column + 1,
            },
            "rows": [{"values": [cell]}],
            "fields": fields,
        }
    }


def build_write_requests(sheet_id: int, row_number: int, wager: SheetWager,
                         column_layout: dict[int, int] | None = None) -> list[dict]:
    values = {
        TargetField.DATE: wager.event_date,
        TargetField.BOOK: wager.book,
        TargetField.SELECTION: wager.selection,
        TargetField.STAKE: wager.stake,
        TargetField.ODDS: wager.odds,
    }
    notes = dict(wager.notes)
    if wager.book_name and not wager.book:
        # Book stays blank for the account prefix to be added by hand; the note
        # says which sportsbook the screenshot came from.
        notes[TargetField.BOOK.value] = "\n".join(
            item for item in (wager.book_name, notes.get(TargetField.BOOK.value)) if item
        )
    requests = [
        _cell_request(sheet_id, row_number, column,
                      _extended_value(values[target], target), notes.get(target.value))
        for target, column in TARGET_COLUMNS.items()
    ]
    if wager.fair_odds is not None:
        requests.append(_cell_request(sheet_id, row_number, FAIR_COLUMN,
                                      {"numberValue": float(wager.fair_odds)}))
    if wager.grade is not None:
        requests.append(_cell_request(sheet_id, row_number, RESULT_COLUMN,
                                      {"stringValue": wager.grade.value}))
    if wager.is_bonus:
        requests.append(_cell_request(sheet_id, row_number, NOTES_COLUMN,
                                      {"stringValue": BONUS_NOTE}))
    if column_layout is not None:
        for request in requests:
            cell_range = request["updateCells"]["range"]
            physical = column_layout[cell_range["startColumnIndex"]]
            cell_range["startColumnIndex"] = physical
            cell_range["endColumnIndex"] = physical + 1
    return requests


@dataclass
class WriteResult:
    """Rows written for new bets, plus bets skipped as sheet duplicates."""

    rows: list[int] = field(default_factory=list)
    written: list[SheetWager] = field(default_factory=list)
    duplicates: list[tuple[SheetWager, int]] = field(default_factory=list)


class GoogleSheetsWriter:
    RETRY_DELAYS_SECONDS = (0.5, 1.5, 3.0)

    def __init__(
        self,
        service: SheetsService,
        spreadsheet_id: str,
        sheet_name: str,
        lock: asyncio.Lock | None = None,
    ) -> None:
        self.service = service
        self.spreadsheet_id = spreadsheet_id
        self.sheet_name = sheet_name
        self._lock = lock or asyncio.Lock()
        self._sheet_id: int | None = None
        self._row_count: int | None = None
        self.reserved_rows: Callable[[], set[int]] = set
        # Bets planned by batches whose write outcome is still unknown. They
        # count as existing rows for duplicate detection.
        self.planned_wagers: Callable[[], list[tuple[int, SheetWager]]] = list
        self.today: Callable[[], date] = date.today
        self._columns: dict[int, int] | None = None
        self._accounts: tuple[float, frozenset[str]] | None = None

    ACCOUNTS_RANGE = "SETTINGS_SB_ACCOUNTS"  # Named range: Ranges!E, one account per row.
    ACCOUNTS_TTL_SECONDS = 600

    async def known_accounts(self) -> frozenset[str] | None:
        """Account names Book may hold (ABC-DK, EX - KAL, ...); None if unreadable."""
        now = time.monotonic()
        if self._accounts and now - self._accounts[0] < self.ACCOUNTS_TTL_SECONDS:
            return self._accounts[1]
        result = await asyncio.to_thread(lambda: self._execute_with_retry(
            lambda: self.service.spreadsheets().values().get(
                spreadsheetId=self.spreadsheet_id, range=self.ACCOUNTS_RANGE,
            )
        ))
        accounts = frozenset(
            str(row[0]).strip() for row in result.get("values", []) if row and str(row[0]).strip()
        )
        if not accounts:
            return None
        self._accounts = (now, accounts)
        return accounts

    def for_sheet(self, sheet_name: str) -> GoogleSheetsWriter:
        """Create an independent tab writer while sharing credentials/service."""
        return GoogleSheetsWriter(self.service, self.spreadsheet_id, sheet_name, self._lock)

    @classmethod
    def from_service_account(
        cls, credentials_file: str, spreadsheet_id: str, sheet_name: str
    ) -> GoogleSheetsWriter:
        credentials = Credentials.from_service_account_file(
            credentials_file,
            scopes=["https://www.googleapis.com/auth/spreadsheets"],
        )
        service = build("sheets", "v4", credentials=credentials, cache_discovery=False)
        return cls(service, spreadsheet_id, sheet_name)

    async def _locked_call(self, function, *args):
        # Thread cancellation does not cancel an HTTP write. Keep the lock until
        # the thread finishes, including during application shutdown.
        async with self._lock:
            task = asyncio.create_task(asyncio.to_thread(function, *args))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                try:
                    await task
                finally:
                    raise

    async def write_many(self, wagers, on_plan=None) -> WriteResult:
        return await self._locked_call(self._write_many_sync, wagers, on_plan)

    async def recover_many(self, rows, wagers):
        await self._locked_call(self._recover_many_sync, rows, wagers)

    def _recover_many_sync(self, rows, wagers):
        snapshots = self._read_many(rows)
        pending_rows, pending_wagers = [], []
        for row_number, wager, snapshot in zip(rows, wagers, snapshots, strict=True):
            try:
                self._verify_values(row_number, wager, snapshot, owner_may_have_edited=True)
                continue
            except (SheetError, ValueError, TypeError):
                pass
            # Prepared columns, grades, and dividers establish outside ownership.
            positions = (0, 1, 2, 4, 5, 6, 11, 12)
            occupied = any(not _blank(snapshot[i] if i < len(snapshot) else "")
                           for i in positions)
            status_cells = [str(snapshot[i]).strip().upper() for i in (7, 8, 9)
                            if i < len(snapshot)]
            if occupied or any(value in {"K", "Y", "N", "R"} for value in status_cells):
                raise SheetConflict(f"Row {row_number} changed; saved write requires review")
            pending_rows.append(row_number)
            pending_wagers.append(wager)
        if pending_rows:
            self._replace_many_sync(pending_rows, pending_wagers)

    def _replace_many_sync(self, rows: list[int], wagers: list[SheetWager]) -> None:
        if len(rows) != len(wagers):
            raise SheetError("Replacement row and wager counts differ")
        self._refresh_column_layout()
        sheet_id, _row_count = self._get_sheet_properties()
        requests: list[dict] = []
        for row_number, wager in zip(rows, wagers, strict=True):
            requests.extend(build_write_requests(sheet_id, row_number, wager, self._columns))
        if requests:
            self._execute_with_retry(
                lambda: self.service.spreadsheets().batchUpdate(
                    spreadsheetId=self.spreadsheet_id,
                    body={"requests": requests},
                )
            )
        self._verify_many_sync(rows, wagers)

    PLAN_ATTEMPTS = 3

    def _write_many_sync(
        self,
        wagers: list[SheetWager],
        on_plan: Callable[[list[int], list[SheetWager]], None] | None,
    ) -> WriteResult:
        for attempt in range(self.PLAN_ATTEMPTS):
            try:
                return self._write_many_attempt(wagers, on_plan)
            except _RowsTaken as exc:
                LOGGER.warning("Planned rows were filled before writing (%s); planning again",
                               exc)
                if attempt == self.PLAN_ATTEMPTS - 1:
                    raise SheetConflict(
                        "Zac Wagers kept changing in the rows chosen for these bets; "
                        "nothing was written."
                    ) from exc
        raise AssertionError("unreachable")

    def _write_many_attempt(
        self,
        wagers: list[SheetWager],
        on_plan: Callable[[list[int], list[SheetWager]], None] | None,
    ) -> WriteResult:
        rows = self._read_rows()
        dates = {wager_date_serial(wager.event_date) for wager in wagers} - {None}
        existing = recent_sheet_bets(rows, self.today(), also_dates=dates)
        planned = self.planned_wagers()
        result = WriteResult()
        for wager, duplicate_row in zip(
            wagers, find_sheet_duplicates(wagers, existing), strict=True
        ):
            if duplicate_row is None:
                duplicate_row = next(
                    (row for row, prior in planned
                     if find_sheet_duplicates([wager], [planned_bet(row, prior)])[0]),
                    None,
                )
            if duplicate_row is None:
                result.written.append(wager)
            else:
                result.duplicates.append((wager, duplicate_row))
        if not result.written:
            return result
        # Same stake, odds, date and pick under another sportsbook: written,
        # because the book may be misread, but pointed at the other row.
        cross_book = find_sheet_duplicates(result.written, existing, ignore_book=True)
        result.written = [
            with_selection_note(wager, f"same bet as row {row} at another book; check")
            if row is not None else wager
            for wager, row in zip(result.written, cross_book, strict=True)
        ]
        to_write = result.written
        reserved = self.reserved_rows()
        row_numbers = find_safe_rows(rows, len(to_write), start_row=1,
                                     excluded_rows=reserved)
        self._row_count = None  # Refresh externally expanded sheet capacity.
        self._get_sheet_properties()
        if row_numbers and row_numbers[-1] > int(self._row_count or 0):
            row_numbers = find_existing_empty_block(
                rows, len(to_write), int(self._row_count or 0), reserved,
            )
            if not row_numbers:
                raise NoSafeRows(
                    f"{self.sheet_name} needs {len(to_write)} consecutive empty wager rows "
                    "after the last wager or divider. No bets were written; results are saved."
                )
        planned_layout = self._columns
        # Re-read the chosen rows just before writing: the owner may have typed
        # a bet into them since the full read. Writing over it would replace
        # their bet and leave their Result next to ours.
        current = self._read_many(row_numbers)
        if self._columns != planned_layout:
            raise _RowsTaken("column layout changed")
        taken = [row for row, snapshot in zip(row_numbers, current, strict=True)
                 if not row_is_open(snapshot)]
        if taken:
            raise _RowsTaken(f"rows {taken}")
        if on_plan:
            on_plan(row_numbers, to_write)
        requests: list[dict] = []
        for row_number, wager in zip(row_numbers, to_write, strict=True):
            requests.extend(build_write_requests(
                int(self._sheet_id), row_number, wager, self._columns))
        self._execute_with_retry(
            lambda: self.service.spreadsheets().batchUpdate(
                spreadsheetId=self.spreadsheet_id,
                body={"requests": requests},
            )
        )
        self._verify_many_sync(row_numbers, to_write)
        result.rows = row_numbers
        return result

    def _refresh_column_layout(self) -> None:
        result = self._execute_with_retry(
            lambda: self.service.spreadsheets().values().get(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{self.sheet_name}'!A1:Z20",
                valueRenderOption="UNFORMATTED_VALUE",
            )
        )
        self._columns = resolve_column_layout(result.get("values", []))

    def _read_span(self) -> tuple[int, str, str]:
        assert self._columns is not None
        first, last = min(self._columns.values()), max(self._columns.values())
        return first, _column_letter(first), _column_letter(last)

    def _canonical_row(self, row: list[Any], first: int) -> list[Any]:
        assert self._columns is not None
        canonical = [""] * 13
        for logical, physical in self._columns.items():
            offset = physical - first
            canonical[logical - 1] = row[offset] if offset < len(row) else ""
        return canonical

    def _read_rows(self) -> list[list[Any]]:
        self._refresh_column_layout()
        first, begin, end = self._read_span()
        result = self._execute_with_retry(
            lambda: self.service.spreadsheets().values().get(
                spreadsheetId=self.spreadsheet_id,
                range=f"'{self.sheet_name}'!{begin}:{end}",
                valueRenderOption="UNFORMATTED_VALUE",
            )
        )
        return [self._canonical_row(row, first) for row in result.get("values", [])]

    def _get_sheet_properties(self) -> tuple[int, int]:
        if self._sheet_id is not None and self._row_count is not None:
            return self._sheet_id, self._row_count
        metadata = self._execute_with_retry(
            lambda: self.service.spreadsheets().get(
                spreadsheetId=self.spreadsheet_id, fields="sheets.properties"
            )
        )
        for sheet in metadata.get("sheets", []):
            properties = sheet["properties"]
            if properties["title"] == self.sheet_name:
                self._sheet_id = int(properties["sheetId"])
                self._row_count = int(properties["gridProperties"]["rowCount"])
                return self._sheet_id, self._row_count
        raise SheetError(f"Sheet not found: {self.sheet_name}")

    async def verify_many(self, rows, wagers) -> bool:
        try:
            await self._locked_call(self._verify_many_sync, rows, wagers)
        except TransientSheetError:
            raise
        except (SheetError, ValueError, TypeError):
            return False
        return True

    def _read_many(self, rows):
        self._refresh_column_layout()
        first, begin, end = self._read_span()
        snapshots = []
        for offset in range(0, len(rows), 100):
            ranges = [f"'{self.sheet_name}'!{begin}{row}:{end}{row}"
                      for row in rows[offset:offset + 100]]
            result = self._execute_with_retry(
                lambda ranges=ranges: self.service.spreadsheets().values().batchGet(
                    spreadsheetId=self.spreadsheet_id, ranges=ranges,
                    valueRenderOption="UNFORMATTED_VALUE",
                )
            )
            returned = result.get("valueRanges", [])
            if len(returned) != len(ranges):
                raise SheetError("Verification response omitted requested rows")
            snapshots.extend(self._canonical_row((item.get("values") or [[]])[0], first)
                             for item in returned)
        return snapshots

    def _verify_many_sync(self, rows, wagers):
        if len(rows) != len(wagers):
            raise SheetError("Recovery row and wager counts differ")
        for row, wager, snapshot in zip(rows, wagers, self._read_many(rows), strict=True):
            self._verify_values(row, wager, snapshot)

    def _verify(self, row_number, wager):
        self._verify_many_sync([row_number], [wager])

    @staticmethod
    def _verify_values(row_number, wager, row, *, owner_may_have_edited=False):
        expected = {
            0: wager.event_date,
            1: wager.book,
            2: wager.selection,
            4: wager.stake,
            5: wager.odds,
        }
        if owner_may_have_edited:
            # A later check of an earlier write: the owner types the account
            # prefix and grades, so only the bet itself proves the write landed.
            del expected[1]
            for position, value in expected.items():
                actual = row[position] if position < len(row) else ""
                if value is None:
                    if not _blank(actual):
                        raise SheetError(f"Row {row_number} holds a different bet")
                elif position == 0:
                    if float(actual) != excel_serial(str(value)):
                        raise SheetError(f"Row {row_number} holds a different bet")
                elif str(actual).strip() != str(value).strip() and not (
                    isinstance(value, (int, float, Decimal))
                    and not _blank(actual) and float(actual) == float(value)
                ):
                    raise SheetError(f"Row {row_number} holds a different bet")
            return
        if wager.is_bonus:
            expected[NOTES_COLUMN - 1] = BONUS_NOTE
        if wager.fair_odds is not None:
            expected[6] = wager.fair_odds
        if wager.grade is not None:
            # Single-pass grading writes Result in the same atomic update, so it
            # is load-bearing sheet data and must be verified like every other
            # written cell -- not left to the deleted deferred-grading path.
            expected[RESULT_COLUMN - 1] = wager.grade.value
        for position, value in expected.items():
            actual = row[position] if position < len(row) else ""
            if value is None:
                if not _blank(actual):
                    raise SheetError(
                        f"Verification failed at row {row_number}, position {position}"
                    )
            elif position == 0:
                if float(actual) != excel_serial(str(value)):
                    raise SheetError(f"Date verification failed at row {row_number}")
            elif str(actual).strip() != str(value).strip():
                if isinstance(value, (int, float, Decimal)) and float(actual) == float(value):
                    continue
                raise SheetError(
                    f"Verification failed at row {row_number}, position {position}: "
                    f"{actual!r} != {value!r}"
                )

    @classmethod
    def _execute_with_retry(cls, request_factory: Callable[[], Any]) -> Any:
        """Retry transient Google transport failures with the same idempotent request."""
        attempts = len(cls.RETRY_DELAYS_SECONDS) + 1
        for attempt in range(attempts):
            try:
                return request_factory().execute()
            except Exception as exc:
                status = getattr(getattr(exc, "resp", None), "status", None)
                transient_http = isinstance(exc, HttpError) and status in {
                    408,
                    429,
                    500,
                    502,
                    503,
                    504,
                }
                transient_os = isinstance(exc, _TRANSIENT_TRANSPORT_ERRORS) or (
                    isinstance(exc, OSError)
                    and exc.errno
                    in {
                        errno.EPIPE,
                        errno.ECONNABORTED,
                        errno.ECONNRESET,
                        errno.ETIMEDOUT,
                        errno.ENETDOWN,
                        errno.ENETUNREACH,
                        errno.EHOSTUNREACH,
                    }
                )
                if not transient_os and not transient_http:
                    raise
                if attempt == attempts - 1:
                    raise TransientSheetError(str(exc)) from exc
                delay = cls.RETRY_DELAYS_SECONDS[attempt]
                LOGGER.warning(
                    "Transient Google Sheets request failure; retrying in %.1fs (%s)",
                    delay,
                    type(exc).__name__,
                )
                time.sleep(delay)

