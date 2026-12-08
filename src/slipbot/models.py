from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _put_spread_line_first(leg: str) -> str:
    player_prop = re.fullmatch(
        r"(?P<label>.+?)\s+(?P<side>[ou])\s*(?P<line>\d+(?:\.\d+)?)\s+(?P<stat>.+)",
        leg.strip(),
        flags=re.IGNORECASE,
    )
    if player_prop:
        return (
            f"{player_prop.group('side')}{player_prop.group('line')} "
            f"{player_prop.group('label')} {player_prop.group('stat')}"
        )
    match = re.fullmatch(
        r"(?P<label>.+?)\s+(?P<line>-?\d+(?:\.\d+)?)",
        leg.strip(),
    )
    if not match:
        return leg.strip()
    # Golf market labels such as "2 Ball - Round 3" end in a number but
    # are not spreads. Preserve the market label and its round number.
    if re.search(r"\b(?:round|rd)\s*$", match.group("label"), flags=re.IGNORECASE):
        return leg.strip()
    line = match.group("line")
    # Sportsbook odds accidentally included in Selection can be three or more
    # digits. Only reorder values in the plausible spread/handicap range.
    if abs(float(line)) > 100:
        return leg.strip()
    label = match.group("label").strip()
    period = re.fullmatch(
        r"(?P<period>1h|2h|[1-4]q|[1-3]p)\s+(?P<team>.+)",
        label,
        flags=re.IGNORECASE,
    )
    if period:
        return f"{period.group('period')} {line} {period.group('team')}"
    return f"{line} {label}"


class TargetField(StrEnum):
    DATE = "event_date"
    BOOK = "book"
    SELECTION = "selection"
    STAKE = "stake"
    ODDS = "odds"


class WagerGrade(StrEnum):
    WON = "Y"
    LOST = "N"
    RETURNED = "R"


class ParsedWager(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    event_date: str | None = None
    book_code: str | None = None
    selection: str | None = None
    stake: float | None = None
    odds: int | None = None
    bet_id: str | None = None
    is_cash: bool = True
    uncertain_fields: list[str] = Field(default_factory=list)
    evidence: str = ""
    grade: WagerGrade | None = None
    # Visible "N Leg" card title. The parser uses this independent count to
    # prevent a partially expanded parlay from becoming a plausible-looking
    # but incomplete sheet row.
    expected_leg_count: int | None = Field(default=None, ge=1, le=100)
    # Printed potential winnings and total return, used only to cross-check
    # the stake and odds; never written to the sheet.
    to_win: float | None = None
    payout: float | None = None
    cashed_out: bool = False

    @model_validator(mode="after")
    def flag_contradictory_odds_sign(self):
        # Evidence is not authoritative enough to rewrite a number, but an
        # explicit contradiction must not become a confidently accepted wager.
        # Ignore individual leg prices when checking a parlay's final price.
        if self.odds is None:
            return self
        parlay = (self.expected_leg_count or 1) > 1 or "," in (self.selection or "")
        label = r"final\s+(?:American\s+)?odds" if parlay else r"(?:final\s+)?odds"
        signed = re.findall(
            rf"\b{label}\s*[:=]?\s*([+\-−–]\s*\d+)\b",
            self.evidence, flags=re.IGNORECASE,
        )
        for token in signed:
            number = int(token.replace("−", "-").replace("–", "-").replace(" ", ""))
            if number == -self.odds and "odds" not in self.uncertain_fields:
                self.uncertain_fields.append("odds")
        return self

    @field_validator("event_date")
    @classmethod
    def valid_date(cls, value: str | None) -> str | None:
        if not value:
            return None
        for pattern in ("%m/%d/%y", "%m/%d/%Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(value.strip(), pattern)
            except ValueError:
                continue
            return f"{parsed.month}/{parsed.day}/{parsed:%y}"
        return None

    @field_validator("stake")
    @classmethod
    def valid_stake(cls, value: float | None) -> float | None:
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise ValueError("stake must be positive")
        return value

    @field_validator("odds")
    @classmethod
    def valid_odds(cls, value: int | None) -> int | None:
        if value == 0:
            # Model extraction is batch-oriented. One OCR-corrupted number must
            # become a rejected card, not invalidate every otherwise valid wager
            # returned alongside it.
            return None
        # Positive American odds have no safe fixed upper bound. Sportsbooks
        # legitimately display six-digit prices for long parlays (a real
        # FanDuel fixture contains +138044), so magnitude alone is not evidence
        # that OCR invented the value.
        return value

    @field_validator("selection")
    @classmethod
    def normalize_selection(cls, value: str | None) -> str | None:
        if not value:
            return None
        normalized = re.sub(r"\s+", " ", value).strip()
        normalized = re.sub(r"\s*\|\s*", ", ", normalized)
        normalized = re.sub(
            r"\bunder\s+(?=\d)",
            "u",
            normalized,
            flags=re.IGNORECASE,
        )
        normalized = re.sub(
            r"\bover\s+(?=\d)",
            "o",
            normalized,
            flags=re.IGNORECASE,
        )
        normalized = re.sub(r"\+(?=\d)", "", normalized)
        normalized = ", ".join(_put_spread_line_first(leg) for leg in normalized.split(","))
        return normalized.lower()


class ParsedBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wagers: list[ParsedWager] = Field(default_factory=list)
    rejected_items: int = 0
    rejected_details: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    # Independent count of wager cards visible in the supplied images, used to
    # detect wagers the model saw but silently failed to return. 0 means the
    # model did not report a count.
    visible_card_count: int = 0

    @field_validator("wagers", mode="before")
    @classmethod
    def isolate_invalid_stakes(cls, value):
        """Keep one corrupted model number from discarding neighboring cards."""
        if not isinstance(value, list):
            return value
        sanitized = []
        for item in value:
            if isinstance(item, dict) and item.get("stake") is not None:
                try:
                    stake = float(item["stake"])
                    valid = math.isfinite(stake) and stake > 0
                except (ValueError, TypeError, OverflowError):
                    valid = False
                if not valid:
                    item = {**item, "stake": None}
                    uncertain = item.get("uncertain_fields", [])
                    if isinstance(uncertain, list):
                        item["uncertain_fields"] = [*uncertain, "stake"]
            sanitized.append(item)
        return sanitized

    @property
    def unaccounted_cards(self) -> int:
        """Cards the model counted but neither returned nor rejected.

        Every visible card must leave a trace: an extracted wager or an
        explicit rejection. Anything else is a wager disappearing silently,
        which is the one failure the user cannot detect from the receipt.
        """
        if not self.visible_card_count:
            return 0
        accounted = len(self.wagers) + self.rejected_items
        return max(0, self.visible_card_count - accounted)


class CardDetailCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_index: int = Field(ge=0)
    selection: str | None
    bet_id: str | None
    footer_stake: float | None = Field(default=None, gt=0)
    footer_odds: int | None = None
    footer_image_index: int | None = Field(default=None, ge=0)
    footer_ordinal: int | None = Field(default=None, ge=0)
    market_labels: list[str] = Field(default_factory=list)
    settlement_text: str | None = None
    evidence: str


class CardDetailAudit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cards: list[CardDetailCheck]
    missing_wagers: list[ParsedWager] = Field(default_factory=list)
    card_order: list[int] = Field(default_factory=list)


class SheetWager(BaseModel):
    event_date: str | None
    book: str | None
    selection: str | None
    stake: Decimal | None
    odds: int | None
    uncertain_fields: set[TargetField] = Field(default_factory=set)
    bet_id: str | None = None
    fair_odds: int | None = None
    grade: WagerGrade | None = None
    # Sportsbook detected on the screenshot. Book stays blank in the sheet so
    # the account prefix can be chosen by hand; this becomes the Book cell note.
    book_name: str | None = None
    # Bonus, free-bet and site-credit wagers are still written, marked BONUS.
    is_bonus: bool = False
    # Cell notes keyed by TargetField value: what the parser could not read
    # cleanly and inferred instead of rejecting the bet.
    notes: dict[str, str] = Field(default_factory=dict)
    # Internal provenance used for reconciliation diagnostics. Sheet writers
    # intentionally ignore these fields.
    source_book_code: str | None = None
    expected_leg_count: int | None = None
    card_id: str | None = None
    evidence: dict = Field(default_factory=dict)

    @property
    def flagged(self) -> bool:
        return bool(self.notes or self.uncertain_fields - {TargetField.BOOK})


@dataclass
class ParseResult:
    """Delivery data plus the evidence needed to inspect every parser decision."""

    wagers: list[SheetWager]
    rejected: int
    rejection_reasons: list[str]
    audit: dict = field(default_factory=dict)

    def __iter__(self):
        yield self.wagers
        yield self.rejected
        yield self.rejection_reasons


UNACCOUNTED_MARKER = "detected but not returned"
# A whole group of screenshots the AI could not read at all.
UNREAD_MARKER = "could not be read"


def format_unaccounted_rejection(count: int) -> str:
    """The one warning that means wagers went missing rather than were read."""
    label = "wager" if count == 1 else "wagers"
    return f"{count} {label} {UNACCOUNTED_MARKER}"


def _concise_reason(reason: str) -> str:
    text = " ".join(reason.strip().split())
    first_sentence = re.split(r"(?<=[a-z0-9)])[.;](?:\s|$)", text, maxsplit=1)[0]
    return first_sentence[:140]


def format_row_list(rows: list[int]) -> str:
    """Render sheet rows compactly: 'row 12', 'rows 12–15' or 'rows 12, 15, 20'."""
    if not rows:
        return ""
    if len(rows) == 1:
        return f"row {rows[0]}"
    ordered = sorted(rows)
    if ordered == list(range(ordered[0], ordered[-1] + 1)):
        return f"rows {ordered[0]}–{ordered[-1]}"
    return "rows " + ", ".join(str(row) for row in ordered)


def describe_wager(wager: SheetWager) -> str:
    """Short human label for receipts: 'ml kansas · $2,000 · -110'."""
    parts = [wager.selection or "unreadable selection"]
    if wager.stake is not None:
        parts.append(f"${wager.stake:,.2f}".replace(".00", ""))
    if wager.odds is not None:
        parts.append(f"{wager.odds:+d}")
    return " · ".join(parts)


class BatchOutcome(BaseModel):
    batch_id: str
    rows_written: list[int] = Field(default_factory=list)
    wagers_added: int = 0
    flagged_wagers: int = 0
    wagers_graded: int = 0
    # One line per skipped duplicate: "<bet> → already in row N".
    duplicates: list[str] = Field(default_factory=list)
    # Cards the parser saw but could not turn into a row at all.
    rejected_items: int = 0
    rejection_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    # "Live" or "Minus" when a command set Fair odds for this upload.
    mode: str | None = None

    @property
    def has_unaccounted_wagers(self) -> bool:
        return any(UNACCOUNTED_MARKER in reason or UNREAD_MARKER in reason
                   for reason in self.rejection_reasons)

    def receipt(self) -> str:
        lines: list[str] = []
        # Never call a batch successful when we know it lost a wager -- that is
        # exactly the reassurance that stops the user checking the sheet.
        if self.has_unaccounted_wagers:
            lines.append("INCOMPLETE - some bets may be missing")
        if self.wagers_added:
            label = "bet" if self.wagers_added == 1 else "bets"
            mode = f" [{self.mode}]" if self.mode else ""
            lines.append(
                f"Added {self.wagers_added} {label} to Zac Wagers "
                f"({format_row_list(self.rows_written)}){mode}"
            )
        else:
            lines.append("No new bets added")
        if self.duplicates:
            label = "duplicate" if len(self.duplicates) == 1 else "duplicates"
            lines.append(f"{len(self.duplicates)} {label} skipped:")
            lines.extend(f"- {item}" for item in self.duplicates[:15])
            if len(self.duplicates) > 15:
                lines.append(f"- +{len(self.duplicates) - 15} more")
        if self.flagged_wagers:
            label = "bet has" if self.flagged_wagers == 1 else "bets have"
            lines.append(f"{self.flagged_wagers} {label} cell notes to check")
        if self.wagers_graded:
            lines.append(f"{self.wagers_graded} graded from the screenshot")
        if self.rejection_reasons:
            lines.append("Not written (resend these):")
            lines.extend(f"- {_concise_reason(item)}" for item in self.rejection_reasons[:10])
            if len(self.rejection_reasons) > 10:
                lines.append(f"- +{len(self.rejection_reasons) - 10} more")
        lines.extend(self.warnings)
        lines.append(f"Batch: {self.batch_id}")
        return "\n".join(lines)
