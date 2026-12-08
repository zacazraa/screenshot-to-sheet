from __future__ import annotations

import re
from collections import Counter
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import ParsedWager

_FANDUEL_STATE_ID = re.compile(r"[a-z]{2}-[a-z]{2}:[0-9a-z]{26}", re.IGNORECASE)
_FANDUEL_LEGACY_ID = re.compile(r"0/\d{7}/\d{7}")


class ObservationSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_id: str
    kind: Literal["screenshot", "fallback_audit"]
    ordinal: int = Field(ge=0)
    frame_start: int | None = Field(default=None, ge=0)
    frame_end: int | None = Field(default=None, ge=0)


class WagerObservation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    observation_id: str
    source: ObservationSource
    wager: ParsedWager


class ReconciliationEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    observations: tuple[WagerObservation, ...] = ()

    @model_validator(mode="after")
    def unique_evidence_ids(self) -> ReconciliationEvidence:
        observation_ids = [item.observation_id for item in self.observations]
        if len(observation_ids) != len(set(observation_ids)):
            raise ValueError("observation IDs must be unique")
        return self


class FieldProvenance(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str
    observation_ids: tuple[str, ...]


class AcceptedWagerDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    wager: ParsedWager
    observation_ids: tuple[str, ...]
    conflicts: tuple[str, ...] = ()
    field_provenance: tuple[FieldProvenance, ...] = ()
    # Field name -> what a person should check. A bet with notes is still
    # written: an inferred row is recoverable, a silently dropped card is not.
    notes: dict[str, str] = Field(default_factory=dict)


class ReconciliationDiagnostic(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    field: str
    values: tuple[str, ...]
    observation_ids: tuple[str, ...]


class ReconciliationResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    accepted: tuple[AcceptedWagerDecision, ...] = ()
    diagnostics: tuple[ReconciliationDiagnostic, ...] = ()


class WagerReconciler:
    """Turn source-aware observations into final, deterministic wager decisions."""

    def reconcile(self, evidence: ReconciliationEvidence) -> ReconciliationResult:
        decisions: list[AcceptedWagerDecision] = []
        decision_sources: list[list[ObservationSource]] = []
        decision_observations: list[list[WagerObservation]] = []
        for observation in sorted(
            evidence.observations,
            key=lambda item: item.source.ordinal,
        ):
            match = next(
                (
                    index
                    for index, decision in enumerate(decisions)
                    if self._same_card(
                        decision.wager,
                        decision_sources[index],
                        observation,
                    )
                ),
                None,
            )
            if match is None:
                # Two readings of the same pixels that disagree on one number
                # are one card misread, not two bets: writing both would add a
                # phantom row that the sheet duplicate check cannot catch.
                match = next(
                    (
                        index
                        for index, decision in enumerate(decisions)
                        if self._same_card_misread(
                            decision.wager, decision_sources[index], observation,
                        )
                    ),
                    None,
                )
            if match is None:
                decisions.append(
                    AcceptedWagerDecision(
                        wager=observation.wager,
                        observation_ids=(observation.observation_id,),
                    )
                )
                decision_sources.append([observation.source])
                decision_observations.append([observation])
                continue
            previous = decisions[match]
            conflicts = tuple(
                dict.fromkeys(
                    (
                        *previous.conflicts,
                        *_core_conflicts(previous.wager, observation.wager),
                    )
                )
            )
            decisions[match] = previous.model_copy(
                update={
                    "wager": self._merge(previous.wager, observation.wager),
                    "observation_ids": (
                        *previous.observation_ids,
                        observation.observation_id,
                    ),
                    "conflicts": conflicts,
                }
            )
            decision_sources[match].append(observation.source)
            decision_observations[match].append(observation)
        accepted: list[AcceptedWagerDecision] = []
        diagnostics: list[ReconciliationDiagnostic] = []
        for decision, observations in zip(decisions, decision_observations, strict=True):
            diagnostics.extend(_observation_diagnostics(observations))
            wager, conflicts = _resolve_core_consensus(decision.wager, observations)
            wager = _discard_malformed_known_id(wager)
            notes = {
                field: f"readings disagreed ({' vs '.join(values)}); check"
                for field, values in conflicts.items()
            }
            wager, finalized_notes = finalize_wager(wager)
            for field, note in finalized_notes.items():
                notes.setdefault(field, note)
            doubts = []
            if wager.grade is None and any(
                    o.wager.grade is not None or "grade" in o.wager.uncertain_fields
                    for o in observations):
                doubts.append("result unclear (won/lost?); left pending")
            if any("is_cash" in o.wager.uncertain_fields for o in observations):
                doubts.append("bonus or cash stake unclear; check")
            if doubts:
                notes["selection"] = "; ".join(
                    item for item in (notes.get("selection"), *doubts) if item)
            accepted.append(decision.model_copy(
                update={
                    "wager": wager,
                    "conflicts": tuple(conflicts),
                    "field_provenance": _field_provenance(wager, observations),
                    "notes": notes,
                }
            ))
        return ReconciliationResult(accepted=tuple(accepted), diagnostics=tuple(diagnostics))

    @staticmethod
    def _same_card(
        current: ParsedWager,
        current_sources: list[ObservationSource],
        incoming: WagerObservation,
    ) -> bool:
        # Distinct visible IDs are enough to keep otherwise identical tickets
        # separate, even when FanDuel uses a format we do not yet recognize.
        # Caesars UUIDs are the exception: a one-character OCR error is common
        # in overlapping views, and an invalid UUID must not split one ticket.
        if (
            current.bet_id
            and incoming.wager.bet_id
            and current.bet_id.casefold() != incoming.wager.bet_id.casefold()
            and "bet_id" not in current.uncertain_fields
            and "bet_id" not in incoming.wager.uncertain_fields
            and not (
                current.book_code == incoming.wager.book_code == "CZR"
                and (
                    not _trustworthy_id(current.bet_id, current.book_code)
                    or not _trustworthy_id(incoming.wager.bet_id, incoming.wager.book_code)
                )
            )
        ):
            return False
        # Invalid known-format IDs are not evidence of distinct tickets. Keep
        # the raw observations for diagnostics, but remove them before matching.
        current = _discard_malformed_known_id(current)
        incoming = incoming.model_copy(update={
            "wager": _discard_malformed_known_id(incoming.wager),
        })
        current_id = (
            current.bet_id
            if _trustworthy_id(current.bet_id, current.book_code)
            else None
        )
        incoming_id = (
            incoming.wager.bet_id
            if _trustworthy_id(incoming.wager.bet_id, incoming.wager.book_code)
            else None
        )
        if (current.bet_id and incoming.wager.bet_id
                and "bet_id" not in current.uncertain_fields
                and "bet_id" not in incoming.wager.uncertain_fields):
            return current.bet_id.casefold() == incoming.wager.bet_id.casefold()
        relationships = [
            _source_relationship(source, incoming.source) for source in current_sources
        ]
        if not {"same_source", "overlap", "adjacent"} & set(relationships):
            return False
        selections_match = bool(
            current.selection
            and incoming.wager.selection
            and (
                current.selection == incoming.wager.selection
                or _selection_is_expansion(current.selection, incoming.wager.selection)
                or (
                    bool(current_id) != bool(incoming_id)
                    and "overlap" in relationships
                    and _selection_has_strong_shared_anchors(
                        current.selection,
                        incoming.wager.selection,
                    )
                )
            )
        )
        if not selections_match:
            return False
        if any(
            getattr(current, field) is not None
            and getattr(incoming.wager, field) is not None
            and getattr(current, field) != getattr(incoming.wager, field)
            for field in ("stake", "odds", "grade")
        ):
            return False
        matching_numeric = sum(
            getattr(current, field) is not None
            and getattr(current, field) == getattr(incoming.wager, field)
            for field in ("stake", "odds")
        )
        if matching_numeric < 1:
            return False
        if "overlap" in relationships:
            return True
        return _strictly_complementary(current, incoming.wager)

    @staticmethod
    def _same_card_misread(
        current: ParsedWager,
        current_sources: list[ObservationSource],
        incoming: WagerObservation,
    ) -> bool:
        """Overlapping readings of one card that disagree on a number or the result."""
        # A single pass lists each card once, so a card this pass already
        # contributed to cannot be the same card again.
        if any(source.source_id == incoming.source.source_id for source in current_sources):
            return False
        if not any(_source_relationship(source, incoming.source) == "overlap"
                   for source in current_sources):
            return False
        wager = incoming.wager
        # Distinct printed IDs are distinct tickets, whatever their format,
        # except a misread Caesars UUID (as in _same_card).
        if (current.bet_id and wager.bet_id
                and current.bet_id.casefold() != wager.bet_id.casefold()
                and not (current.book_code == wager.book_code == "CZR" and not (
                    _trustworthy_id(current.bet_id, "CZR")
                    and _trustworthy_id(wager.bet_id, "CZR")))):
            return False
        if not (current.selection and wager.selection and (
                current.selection.casefold() == wager.selection.casefold()
                or _selection_is_expansion(current.selection, wager.selection))):
            return False
        same = [field for field in ("stake", "odds")
                if getattr(current, field) is not None
                and getattr(current, field) == getattr(wager, field)]
        differ = [field for field in ("stake", "odds")
                  if getattr(current, field) is not None
                  and getattr(wager, field) is not None
                  and getattr(current, field) != getattr(wager, field)]
        # One number may differ, or none (the readings then disagree only on
        # the result, which is cleared to pending with a note).
        return bool(same) and len(differ) <= 1

    @staticmethod
    def _merge(left: ParsedWager, right: ParsedWager) -> ParsedWager:
        grade = left.grade or right.grade
        if left.grade and right.grade and left.grade != right.grade:
            grade = None
        return left.model_copy(
            update={
                "event_date": right.event_date or left.event_date,
                "book_code": right.book_code or left.book_code,
                "selection": right.selection or left.selection,
                "stake": right.stake or left.stake,
                "odds": right.odds or left.odds,
                "bet_id": (
                    right.bet_id
                    if _trustworthy_id(right.bet_id, right.book_code)
                    else left.bet_id
                ),
                "uncertain_fields": list(
                    set(left.uncertain_fields) & set(right.uncertain_fields)
                ),
                "evidence": right.evidence or left.evidence,
                "grade": grade,
                "expected_leg_count": right.expected_leg_count or left.expected_leg_count,
                "to_win": right.to_win or left.to_win,
                "payout": right.payout or left.payout,
                "cashed_out": left.cashed_out or right.cashed_out,
                # One reading that quotes bonus/free-bet funding marks the bet BONUS.
                "is_cash": left.is_cash and right.is_cash,
            }
        )


def _trustworthy_id(value: str | None, book_code: str | None = None) -> bool:
    if not value:
        return False
    if book_code == "FD":
        return bool(
            _FANDUEL_STATE_ID.fullmatch(value)
            or _FANDUEL_LEGACY_ID.fullmatch(value)
        )
    if book_code == "FAN":
        return value.isdigit() and len(value) == 17
    if book_code == "CZR":
        return bool(
            re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-1[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12}",
                value,
                flags=re.IGNORECASE,
            )
        )
    if value.isdigit() and len(value) == 17:
        return True
    return bool(
        re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
            value,
            flags=re.IGNORECASE,
        )
    )


def _discard_malformed_known_id(wager: ParsedWager) -> ParsedWager:
    if wager.bet_id and wager.book_code in {"CZR", "FAN", "FD"} and not _trustworthy_id(
        wager.bet_id,
        wager.book_code,
    ):
        return wager.model_copy(update={"bet_id": None})
    return wager


def _source_relationship(left: ObservationSource, right: ObservationSource) -> str:
    if left.source_id == right.source_id:
        return "same_source"
    if left.frame_start is None or left.frame_end is None:
        return "none"
    if right.frame_start is None or right.frame_end is None:
        return "none"
    if left.frame_start <= right.frame_end and right.frame_start <= left.frame_end:
        return "overlap"
    if left.kind == right.kind == "screenshot" and min(
        abs(left.frame_start - right.frame_end),
        abs(right.frame_start - left.frame_end),
    ) == 1:
        return "adjacent"
    return "none"


def _strictly_complementary(left: ParsedWager, right: ParsedWager) -> bool:
    optional_fields = ("event_date", "stake", "odds", "bet_id", "grade")
    left_adds = any(
        getattr(left, field) is not None and getattr(right, field) is None
        for field in optional_fields
    )
    right_adds = any(
        getattr(right, field) is not None and getattr(left, field) is None
        for field in optional_fields
    )
    selection_differs = left.selection != right.selection and bool(
        left.selection
        and right.selection
        and _selection_is_expansion(left.selection, right.selection)
    )
    return left_adds or right_adds or selection_differs


_FLAG_ONLY_MARKERS = ("flag-only", "flags only", "country flags", "flag icons")


def _readable_legs(selection: str | None) -> list[str]:
    return [leg.strip() for leg in (selection or "").split(",")
            if leg.strip() and "?" not in leg]


def finalize_wager(wager: ParsedWager) -> tuple[ParsedWager, dict[str, str]]:
    """Make the best possible row from a card and say what needs checking.

    Nothing is rejected here. Unreadable parts stay blank or become `[?]`,
    and an incomplete parlay keeps its leg count plus whatever legs were read.
    """
    notes: dict[str, str] = {}
    uncertain = set(wager.uncertain_fields)
    selection = (wager.selection or "").strip() or None
    expected = wager.expected_leg_count
    legs = [leg.strip() for leg in (selection or "").split(",") if leg.strip()]
    readable = _readable_legs(selection)
    generic = re.fullmatch(r"(\d+)[- ]leg(?:ged)?\s+(?:parlay|sgp(?:\s+stack)?)",
                           selection or "", flags=re.IGNORECASE)
    if generic:
        # A card-type label is not a leg, even when the leg count is known.
        expected = expected or int(generic[1])
        legs, readable = [], []
    if expected and expected > 1 and (len(readable) < expected or generic):
        # Show every leg seen, including `[?]` placeholders, so a person can
        # finish the row from the card; the note says how many are missing.
        shown = ", ".join(legs)
        selection = f"{expected}-leg parlay" + (f": {shown}" if shown else "")
        notes["selection"] = (
            f"only {len(readable)} of {expected} legs readable" if readable
            else f"{expected}-leg parlay; legs not readable"
        )
        uncertain.discard("selection")
    elif expected and len(legs) > expected:
        notes["selection"] = f"card says {expected} legs but {len(legs)} were read; check"
    elif selection is None:
        selection = "[?]"
        notes["selection"] = "selection not readable"
    elif selection.casefold() == "ml ?":
        notes["selection"] = "selected side cut off in the screenshot"
    elif "?" in selection:
        notes["selection"] = "part of the selection unreadable"
    elif re.match(r"^o\s*/\s*u\s*\d", selection, flags=re.IGNORECASE):
        notes["selection"] = "over/under side unclear"
    elif re.fullmatch(r"(?:under|over)\s+\d+(?:\.\d+)?|[ou]\s*\d+(?:\.\d+)?",
                      selection, flags=re.IGNORECASE):
        notes["selection"] = "total is missing its matchup; check"
    elif any(marker in wager.evidence.casefold() for marker in _FLAG_ONLY_MARKERS):
        notes["selection"] = "team read from flags only; check"
    elif "selection" in uncertain:
        notes["selection"] = "selection unclear; check"
    for field in ("stake", "odds"):
        if getattr(wager, field) is None:
            notes[field] = f"{field} not visible"
        elif field in uncertain:
            notes[field] = f"{field} unclear; check"
    if wager.event_date is None:
        notes["event_date"] = "date not visible"
    elif "event_date" in uncertain:
        notes["event_date"] = "date unclear; check"
    mismatch = _payout_mismatch(wager)
    if mismatch and "odds" not in notes:
        notes["odds"] = mismatch
    if wager.cashed_out:
        notes["selection"] = "; ".join(
            item for item in (notes.get("selection"), "cashed out; grade by hand") if item)
    return wager.model_copy(update={
        "selection": selection,
        "expected_leg_count": expected,
        "uncertain_fields": sorted(uncertain),
    }), notes


def _payout_mismatch(wager: ParsedWager) -> str | None:
    """A note when stake x odds disagrees with the slip's own printed return.

    It catches a stake/payout swap or one leg's price read as the parlay price.
    Bonus bets pay winnings only, so either reading of their return is accepted.
    """
    if wager.stake is None or wager.odds is None or abs(wager.odds) < 100:
        return None
    stake = float(wager.stake)
    profit = stake * wager.odds / 100 if wager.odds > 0 else stake * 100 / -wager.odds
    printed = [(value, kind) for value, kind in ((wager.to_win, "to win"),
                                                  (wager.payout, "payout"))
               if value is not None and value > 0]
    if not printed:
        return None
    for value, kind in printed:
        expected = [profit] if kind == "to win" else [stake + profit]
        if not wager.is_cash:
            expected.append(profit)
        if any(abs(value - target) <= max(1.0, 0.02 * target) for target in expected):
            return None
    value, kind = printed[0]
    return (f"stake and odds don't match the slip's {kind} (${value:,.2f}); "
            "check stake and odds")


def _core_conflicts(left: ParsedWager, right: ParsedWager) -> tuple[str, ...]:
    return tuple(
        field
        for field in ("selection", "stake", "odds")
        if getattr(left, field) is not None
        and getattr(right, field) is not None
        and getattr(left, field) != getattr(right, field)
    )


def _view(observation: WagerObservation) -> tuple | str:
    """The screenshots a reading came from: re-reads of one view share it."""
    source = observation.source
    if source.frame_start is not None and source.frame_end is not None:
        return (source.frame_start, source.frame_end)
    return source.source_id


def _resolve_core_consensus(
    merged: ParsedWager,
    observations: list[WagerObservation],
) -> tuple[ParsedWager, dict[str, tuple[str, ...]]]:
    """Pick each core field's best-supported value; report real disagreements."""
    updates: dict[str, object] = {}
    conflicts: dict[str, tuple[str, ...]] = {}
    uncertain = set(merged.uncertain_fields)
    grades = {o.wager.grade for o in observations if o.wager.grade is not None}
    if len(grades) > 1 or any("grade" in o.wager.uncertain_fields for o in observations):
        updates["grade"] = None
    counts = {o.wager.expected_leg_count for o in observations
              if o.wager.expected_leg_count is not None}
    if len(counts) > 1:
        updates["expected_leg_count"] = max(counts)
    for field in ("selection", "stake", "odds", "event_date"):
        supported = [
            observation
            for observation in observations
            if getattr(observation.wager, field) is not None
        ]
        reliable = [
            observation
            for observation in supported
            if field not in observation.wager.uncertain_fields
        ]
        # A re-read of the same screenshots repeating a doubtful value is not
        # confirmation; only a reading of other screenshots clears the doubt.
        doubted_views = {_view(o) for o in supported if field in o.wager.uncertain_fields}
        if reliable and any(_view(o) not in doubted_views for o in reliable):
            uncertain.discard(field)
        elif supported:
            uncertain.add(field)
        considered = reliable or supported
        # Re-reading the same pixels is correlated evidence. A primary pass and
        # its audits get one vote per value for that frame range, regardless of
        # how many times the model repeats the reading. Keep disagreements too.
        # Ordered by pass so ties, tie-breaks and notes are deterministic.
        votes: dict[tuple, None] = {}
        for observation in sorted(considered, key=lambda item: item.source.ordinal):
            source = observation.source
            identity = (
                (source.frame_start, source.frame_end)
                if source.frame_start is not None and source.frame_end is not None
                else source.source_id
            )
            votes[(identity, getattr(observation.wager, field))] = None
        counts = Counter(value for _, value in votes)
        if len(counts) == 1:
            updates[field] = next(iter(counts))
            continue
        if not counts:
            continue
        if field == "selection" and _all_selection_expansions(
            [str(value) for value in counts]
        ):
            updates[field] = max(counts, key=lambda value: len(str(value)))
            continue
        if field == "selection":
            identified = [
                observation
                for observation in considered
                if _trustworthy_id(
                    observation.wager.bet_id,
                    observation.wager.book_code,
                )
            ]
            if len(identified) == 1 and all(
                _selection_has_strong_shared_anchors(
                    str(getattr(identified[0].wager, field)),
                    str(getattr(observation.wager, field)),
                )
                for observation in considered
            ):
                updates[field] = getattr(identified[0].wager, field)
                continue
        value, count = counts.most_common(1)[0]
        if count <= len(votes) // 2:
            # A tie between readings: the latest pass (the focused audit) wins.
            latest = max(considered, key=lambda observation: observation.source.ordinal)
            value = getattr(latest.wager, field)
        # Even an outvoted reading is worth a look: the cell gets a note
        # instead of the bet being dropped or silently trusted.
        conflicts[field] = tuple(
            dict.fromkeys(str(item) for item in (value, *counts))
        )
        updates[field] = value
    updates["uncertain_fields"] = sorted(uncertain)
    if updates:
        merged = merged.model_copy(update=updates)
    return merged, conflicts


def _all_selection_expansions(values: list[str]) -> bool:
    return all(
        _selection_is_expansion(left, right)
        for index, left in enumerate(values)
        for right in values[index + 1 :]
    )


def _selection_is_expansion(left: str, right: str) -> bool:
    left_legs = [leg.strip() for leg in left.casefold().split(",")]
    right_legs = [leg.strip() for leg in right.casefold().split(",")]
    if len(left_legs) != len(right_legs):
        return False
    for left_leg, right_leg in zip(left_legs, right_legs, strict=True):
        if set(re.findall(r"-?\d+(?:\.\d+)?", left_leg)) != set(
            re.findall(r"-?\d+(?:\.\d+)?", right_leg)
        ):
            return False
        left_tokens = set(re.findall(r"[a-z]+", left_leg))
        right_tokens = set(re.findall(r"[a-z]+", right_leg))
        if not left_tokens or not right_tokens:
            return False
        if not (left_tokens <= right_tokens or right_tokens <= left_tokens):
            return False
    return True


def _selection_has_strong_shared_anchors(left: str, right: str) -> bool:
    left_numbers = set(re.findall(r"-?\d+(?:\.\d+)?", left))
    right_numbers = set(re.findall(r"-?\d+(?:\.\d+)?", right))
    if left_numbers and right_numbers and left_numbers != right_numbers:
        return False
    ignored = {"ml", "mls", "sgp", "parlay", "cup", "leg", "w"}
    left_tokens = set(re.findall(r"[a-z]+", left.casefold())) - ignored
    right_tokens = set(re.findall(r"[a-z]+", right.casefold())) - ignored
    shared = left_tokens & right_tokens
    return len(shared) >= 2 and len(shared) / min(
        len(left_tokens), len(right_tokens)
    ) >= 0.67


def _field_provenance(
    wager: ParsedWager,
    observations: list[WagerObservation],
) -> tuple[FieldProvenance, ...]:
    result: list[FieldProvenance] = []
    for field in (
        "selection",
        "stake",
        "odds",
        "event_date",
        "grade",
        "bet_id",
        "book_code",
        "expected_leg_count",
    ):
        final = getattr(wager, field)
        if final is None:
            continue
        supporting = []
        for observation in observations:
            observed = getattr(observation.wager, field)
            matches = observed == final
            if field == "selection" and observed:
                matches = matches or _selection_is_expansion(str(observed), str(final))
            if matches:
                supporting.append(observation.observation_id)
        if supporting:
            result.append(
                FieldProvenance(field=field, observation_ids=tuple(supporting))
            )
    return tuple(result)


def _observation_diagnostics(
    observations: list[WagerObservation],
) -> tuple[ReconciliationDiagnostic, ...]:
    result: list[ReconciliationDiagnostic] = []
    for field, code in (
        ("grade", "grade_conflict"),
        ("event_date", "optional_date_conflict"),
        ("book_code", "sportsbook_conflict"),
    ):
        relevant = [
            observation
            for observation in observations
            if getattr(observation.wager, field) is not None
        ]
        values = tuple(
            dict.fromkeys(str(getattr(observation.wager, field)) for observation in relevant)
        )
        if len(values) <= 1:
            continue
        result.append(
            ReconciliationDiagnostic(
                code=code,
                field=field,
                values=values,
                observation_ids=tuple(
                    observation.observation_id for observation in relevant
                ),
            )
        )
    return tuple(result)
