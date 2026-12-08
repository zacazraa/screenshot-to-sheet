"""Sheet-based duplicate detection.

A screenshot's bet ID is too unreliable to be a duplicate key, so a bet is a
duplicate when the sheet already holds a row with the same stake, odds and
date and an equivalent selection. Genuine repeat bets are entered by hand.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any

from .book_codes import BOOK_NAMES
from .models import SheetWager
from .team_names import canonical_college_names, team_names_for

DUPLICATE_WINDOW_DAYS = 14
_SHEET_EPOCH = date(1899, 12, 30)
_LEG_SEPARATOR = re.compile(r"\s*,\s*|\s*\|\s*|\s+/\s+")
_GENERIC_PARLAY = re.compile(r"^(\d+)[- ]leg(?:ged)?\s+(?:parlay|sgp(?:\s+stack)?)\s*:?\s*", re.I)
_MARKET_WORDS = {
    "championship", "champion", "playoffs", "mvp", "cup", "series", "winner", "natty",
    "coty", "roty", "oroy", "droy", "conference", "conf", "east", "west", "afc", "nfc",
    "world", "stanley", "outright", "atd", "hr", "tt", "parlay", "sgp", "draw", "ko", "sub",
    "dec", "pts", "reb", "ast", "rec", "yds", "sog", "goalscorer", "nrfi", "yrfi",
}
_TOTAL_MATCHUP = re.compile(r"^([ou]\d+(?:\.\d+)?)\s+(.+?)/(.+)$")
# "georgia tech 24.5" and "kansas/texas o54.5" put the line last.
_TRAILING_LINE = re.compile(r"^([^\d?]+?)\s+([ou]?-?\d+(?:\.\d+)?)$")
_TOKEN = re.compile(r"[\s/]+")


@dataclass(frozen=True)
class _SelectionShape:
    legs: frozenset[str]
    leg_count: int
    has_unknown: bool


@dataclass(frozen=True)
class SheetBet:
    """The comparable fields of one existing sheet row."""

    row: int
    date_serial: int | None
    selection: str
    stake: Decimal | None
    odds: int | None
    # Sportsbook code ("CZR") from the Book cell, when the owner has typed it.
    book: str | None = None


def date_serial(value: date) -> int:
    return (value - _SHEET_EPOCH).days


def wager_date_serial(event_date: str | None) -> int | None:
    if not event_date:
        return None
    try:
        return date_serial(datetime.strptime(event_date, "%m/%d/%y").date())
    except ValueError:
        return None


def _cell_date_serial(value: Any, today: date) -> int | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    text = str(value or "").strip()
    for pattern in ("%m/%d/%y", "%m/%d/%Y"):
        try:
            return date_serial(datetime.strptime(text, pattern).date())
        except ValueError:
            continue
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})", text)
    if match:
        try:
            return date_serial(date(today.year, int(match[1]), int(match[2])))
        except ValueError:
            return None
    return None


def money_value(value: Any) -> Decimal | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value).replace("$", "").replace(",", "").strip()).quantize(
            Decimal("0.01")
        )
    except (InvalidOperation, ValueError):
        return None


def _odds(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).replace(",", "").replace("+", "").strip())
    except (InvalidOperation, ValueError):
        return None
    return int(number) if number == number.to_integral_value() else None


def _normalize_leg(leg: str) -> str:
    text = unicodedata.normalize("NFKD", leg)
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = " ".join(text.casefold().split())
    text = re.sub(r"\bover\s+(?=\d)", "o", text)
    text = re.sub(r"\bunder\s+(?=\d)", "u", text)
    text = re.sub(r"\+(?=\d)", "", text)
    # Periods only matter inside numbers ("o5.5"); "st." and "st" are the same.
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", "", text)
    text = canonical_college_names(text)
    text = re.sub(r"^(.+?)\s+ml$", r"ml \1", text)
    text = _TRAILING_LINE.sub(r"\2 \1", text)
    # The sheet often writes a moneyline as the bare team ("kansas st").
    if (not re.search(r"\d|\?", text) and len(text.split()) <= 3
            and not re.match(r"(?:ml|no|yes|draw|btts)\b", text)
            and not _MARKET_WORDS & set(text.split())):
        text = f"ml {text}"
    total = _TOTAL_MATCHUP.match(text)
    if total:
        teams = sorted((total[2].strip(), total[3].strip()))
        text = f"{total[1]} {teams[0]}/{teams[1]}"
    return text.strip()


@lru_cache(maxsize=8192)
def _shape(selection: str | None) -> _SelectionShape:
    text = (selection or "").strip()
    expected = None
    generic = _GENERIC_PARLAY.match(text)
    if generic:
        expected = int(generic[1])
        text = text[generic.end():]
    legs = [_normalize_leg(leg) for leg in _LEG_SEPARATOR.split(text) if leg.strip()]
    unknown = [leg for leg in legs if "?" in leg]
    known = frozenset(leg for leg in legs if "?" not in leg)
    count = expected or len(legs)
    return _SelectionShape(known, count, bool(unknown) or count > len(legs))


def _typo(left: str, right: str) -> bool:
    """One substituted or swapped letter (or one dropped letter in a long name)."""
    if left == right:
        return True
    if min(len(left), len(right)) < 5 or re.search(r"\d", left + right):
        return False
    if len(left) == len(right):
        diffs = [index for index, (a, b) in enumerate(zip(left, right, strict=True)) if a != b]
        if len(diffs) == 1:
            return True
        return (len(diffs) == 2 and diffs[1] == diffs[0] + 1
                and left[diffs[0]] == right[diffs[1]] and left[diffs[1]] == right[diffs[0]])
    shorter, longer = sorted((left, right), key=len)
    if len(longer) - len(shorter) != 1 or len(shorter) < 6:
        return False
    return any(longer[:index] + longer[index + 1:] == shorter for index in range(len(longer)))


def _legs_match(left: str, right: str) -> bool:
    """Same leg allowing one misread letter; every number and side must agree."""
    if left == right:
        return True
    if _same_teams(left, right):
        return True
    a, b = _TOKEN.split(left), _TOKEN.split(right)
    if len(a) != len(b):
        return False
    differing = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    return len(differing) == 1 and _typo(*differing[0])


def _same_teams(left: str, right: str) -> bool:
    """`u6.5 carolina/winnipeg` = `u6.5 hurricanes/jets`: a city stands for its teams.

    The market and line must be identical; only team names may differ, and each
    city must be the home of the nickname it is paired with.
    """
    a, b = left.split(" ", 1), right.split(" ", 1)
    if len(a) != 2 or len(b) != 2 or a[0] != b[0]:
        return False
    left_teams, right_teams = a[1].split("/"), b[1].split("/")
    if len(left_teams) != len(right_teams) or len(left_teams) > 2:
        return False
    options = [right_teams] if len(right_teams) == 1 else [right_teams, right_teams[::-1]]
    return any(
        all(team_names_for(x) & team_names_for(y) for x, y in zip(left_teams, order, strict=True))
        for order in options
    )


def _legs_cover(smaller: frozenset[str], larger: frozenset[str]) -> bool:
    """Whether each leg in smaller pairs with its own distinct leg in larger."""
    remaining = set(larger)
    for leg in sorted(smaller, key=lambda item: item not in larger):
        partner = leg if leg in remaining else next(
            (other for other in sorted(remaining) if _legs_match(leg, other)), None
        )
        if partner is None:
            return False
        remaining.remove(partner)
    return True


def selections_match(left: str | None, right: str | None) -> bool:
    """Whether two selections describe the same bet, allowing for reading noise."""
    a, b = _shape(left), _shape(right)
    if not a.leg_count or not b.leg_count or a.leg_count != b.leg_count:
        return False
    smaller, larger = sorted((a.legs, b.legs), key=len)
    if a.has_unknown or b.has_unknown:
        return _legs_cover(smaller, larger) and bool(smaller or (a.has_unknown and b.has_unknown))
    return len(a.legs) == len(b.legs) and _legs_cover(smaller, larger)


_BOOK_CODES_BY_NAME = {
    name.casefold(): code.removeprefix("EX - ").removeprefix("OS - ").upper()
    for code, name in BOOK_NAMES.items()
}


def sheet_book_code(value: Any) -> str | None:
    """`XYZ-CZR` -> `CZR`, `EX - KAL` -> `KAL`: the sportsbook part of a Book cell."""
    text = str(value or "").strip()
    if not text:
        return None
    if " - " in text:
        return text.rsplit(" - ", 1)[1].strip().upper() or None
    return text.rsplit("-", 1)[-1].strip().upper() or None


def wager_book_code(wager: SheetWager) -> str | None:
    """The sportsbook the parser identified: `Caesars (CZR)` -> `CZR`."""
    name = (wager.book_name or "").strip()
    if not name:
        return None
    code = re.search(r"\(([^)]+)\)\s*$", name)
    if code:
        return code[1].strip().upper()
    return _BOOK_CODES_BY_NAME.get(name.casefold(), name.upper())


def _same_bet(
    wager: SheetWager, other_date: int | None, other_selection: str | None,
    other_stake: Decimal | None, other_odds: int | None, other_book: str | None = None,
    *, ignore_book: bool = False,
) -> bool:
    # The same pick at two sportsbooks is two bets.
    own_book = wager_book_code(wager)
    if not ignore_book and own_book and other_book and own_book != other_book:
        return False
    stake = money_value(wager.stake)
    if stake is None or other_stake is None or stake != other_stake:
        return False
    if wager.odds is None or other_odds is None or wager.odds != other_odds:
        return False
    own_date = wager_date_serial(wager.event_date)
    if own_date is not None and other_date is not None and own_date != other_date:
        return False
    return selections_match(wager.selection, other_selection)


def recent_sheet_bets(
    rows: list[list[Any]], today: date, window_days: int = DUPLICATE_WINDOW_DAYS,
    start_row: int = 1, also_dates: set[int] | frozenset[int] = frozenset(),
) -> list[SheetBet]:
    """Rows a new bet could duplicate, from canonical B:N sheet rows.

    That is rows dated within the window (or later), undated rows (a slip whose
    date could not be read, or a future), and rows on `also_dates` -- the dates
    of the bets being checked, so resending an old slip is still caught.
    """
    cutoff = date_serial(today) - window_days
    bets: list[SheetBet] = []
    for index, row in enumerate(rows):
        cells = [*row, *([""] * max(0, 6 - len(row)))]
        selection = str(cells[2] or "").strip()
        if not selection or "^" in selection:
            continue
        serial = _cell_date_serial(cells[0], today)
        if serial is not None and serial < cutoff and serial not in also_dates:
            continue
        stake, odds = money_value(cells[4]), _odds(cells[5])
        if stake is None or odds is None:
            continue
        bets.append(SheetBet(start_row + index, serial, selection, stake, odds,
                             sheet_book_code(cells[1])))
    return bets


def planned_bet(row: int, wager: SheetWager) -> SheetBet:
    """A bet whose row is planned but not yet confirmed in the sheet."""
    return SheetBet(row, wager_date_serial(wager.event_date), wager.selection or "",
                    money_value(wager.stake), wager.odds, wager_book_code(wager))


def find_sheet_duplicates(
    wagers: list[SheetWager], existing: list[SheetBet], *, ignore_book: bool = False,
) -> list[int | None]:
    """For each wager, the sheet row it duplicates, or None when it is new.

    `ignore_book` finds the same bet recorded under another sportsbook: the
    bet is still written (the book may have been misread), with a note.
    """
    result: list[int | None] = []
    for wager in wagers:
        match = next(
            (bet.row for bet in existing
             if _same_bet(wager, bet.date_serial, bet.selection, bet.stake, bet.odds,
                          bet.book, ignore_book=ignore_book)),
            None,
        )
        result.append(match)
    return result


def collapse_batch_duplicates(
    wagers: list[SheetWager],
) -> tuple[list[SheetWager], list[SheetWager]]:
    """Keep the first of identical bets within one upload; return (kept, repeats)."""
    kept: list[SheetWager] = []
    repeats: list[SheetWager] = []
    for wager in wagers:
        match = next(
            (index for index, prior in enumerate(kept) if _same_bet(
                wager, wager_date_serial(prior.event_date), prior.selection,
                money_value(prior.stake), prior.odds, wager_book_code(prior),
            )),
            None,
        )
        if match is None:
            if any(_same_bet(wager, wager_date_serial(prior.event_date), prior.selection,
                             money_value(prior.stake), prior.odds, wager_book_code(prior),
                             ignore_book=True) for prior in kept):
                wager = with_selection_note(
                    wager, "same bet as another in this upload at another book; check")
            kept.append(wager)
            continue
        repeats.append(wager)
        prior = kept[match]
        # Two screenshots of one card: keep whichever reading needs less review.
        if len(wager.notes) < len(prior.notes) or (
            len(wager.notes) == len(prior.notes)
            and len(wager.selection or "") > len(prior.selection or "")
        ):
            kept[match] = wager.model_copy(update={
                "event_date": wager.event_date or prior.event_date,
                "grade": wager.grade or prior.grade,
                "book_name": wager.book_name or prior.book_name,
            })
    return kept, repeats


def with_selection_note(wager: SheetWager, note: str) -> SheetWager:
    """Add a Selection cell note in place (callers track bets by identity)."""
    wager.notes["selection"] = "; ".join(
        item for item in (wager.notes.get("selection"), note) if item)
    return wager


def today_in(timezone: str) -> date:
    from zoneinfo import ZoneInfo

    return datetime.now(ZoneInfo(timezone)).date()
