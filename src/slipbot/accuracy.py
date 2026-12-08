from __future__ import annotations

import re
from collections import Counter

from pydantic import BaseModel, ConfigDict, Field

from .models import WagerGrade
from .reconciliation import ReconciliationResult


class GoldenWager(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    selection: str
    stake: float = Field(gt=0)
    odds: int
    bet_id: str | None = None
    grade: WagerGrade | None = None


class GoldenBatch(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    visible_card_count: int = Field(ge=0)
    wagers: tuple[GoldenWager, ...] = ()


class AccuracyReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    accounting_rate: float
    core_field_accuracy: float
    grade_accuracy: float
    known_duplicates: int
    incomplete_presented_as_complete: int
    passes_release_gates: bool


def evaluate_accuracy(
    golden: GoldenBatch,
    actual: ReconciliationResult,
) -> AccuracyReport:
    accounted = len(actual.accepted)
    accounting_rate = (
        accounted / golden.visible_card_count if golden.visible_card_count else float(not accounted)
    )

    unused = set(range(len(actual.accepted)))
    core_correct = 0
    exact_correct = 0
    grade_correct = 0
    for expected in golden.wagers:
        candidates = [i for i in sorted(unused) if (
            actual.accepted[i].wager.bet_id == expected.bet_id if expected.bet_id else
            (actual.accepted[i].wager.selection == expected.selection
             and actual.accepted[i].wager.stake == expected.stake
             and actual.accepted[i].wager.odds == expected.odds)
        )]
        wager = None
        if candidates:
            index = candidates[0]
            unused.remove(index)
            wager = actual.accepted[index].wager
        if wager is not None:
            correct = (wager.selection == expected.selection,
                       wager.stake == expected.stake, wager.odds == expected.odds)
            core_correct += sum(correct)
            exact_correct += int(all(correct))
            grade_correct += int(wager.grade == expected.grade)

    core_total = len(golden.wagers) * 3
    core_accuracy = core_correct / core_total if core_total else 1.0
    grade_accuracy = (
        grade_correct / len(golden.wagers)
        if golden.wagers
        else float(not actual.accepted)
    )
    ids = [item.wager.bet_id for item in actual.accepted if item.wager.bet_id]
    known_duplicates = sum(count - 1 for count in Counter(ids).values() if count > 1)
    incomplete = sum(
        _incomplete_wager(item.wager.selection, item.wager.expected_leg_count)
        for item in actual.accepted
    )
    passes = (
        accounting_rate == 1.0
        and core_accuracy >= 0.99
        and not unused
        and (exact_correct / len(golden.wagers) if golden.wagers else 1.0) >= 0.99
        and grade_accuracy == 1.0
        and known_duplicates == 0
        and incomplete == 0
    )
    return AccuracyReport(
        accounting_rate=accounting_rate,
        core_field_accuracy=core_accuracy,
        grade_accuracy=grade_accuracy,
        known_duplicates=known_duplicates,
        incomplete_presented_as_complete=incomplete,
        passes_release_gates=passes,
    )


def _incomplete_wager(selection: str | None, expected_leg_count: int | None) -> bool:
    """A parlay missing legs without the visible `N-leg parlay` label."""
    if not expected_leg_count or expected_leg_count < 2:
        return False
    if not selection:
        return True
    if re.match(r"\d+[- ]leg(?:ged)?\s+(?:parlay|sgp(?:\s+stack)?)", selection, re.I):
        return False
    return len([leg for leg in selection.split(",") if leg.strip()]) != expected_leg_count
