import json
from pathlib import Path

from slipbot.accuracy import GoldenBatch, GoldenWager, evaluate_accuracy
from slipbot.models import ParsedWager, WagerGrade
from slipbot.reconciliation import (
    AcceptedWagerDecision,
    ReconciliationEvidence,
    ReconciliationResult,
    WagerReconciler,
)


def test_perfect_golden_batch_passes_every_release_gate() -> None:
    golden = GoldenBatch(
        visible_card_count=1,
        wagers=(
            GoldenWager(
                selection="ml yankees",
                stake=1000,
                odds=365,
                bet_id="26309078033066608",
                grade=WagerGrade.WON,
            ),
        ),
    )
    actual = ReconciliationResult(
        accepted=(
            AcceptedWagerDecision(
                wager=ParsedWager(
                    selection="ML Yankees",
                    stake=1000,
                    odds=365,
                    bet_id="26309078033066608",
                    grade=WagerGrade.WON,
                ),
                observation_ids=("fixture",),
            ),
        )
    )

    report = evaluate_accuracy(golden, actual)

    assert report.accounting_rate == 1
    assert report.core_field_accuracy == 1
    assert report.grade_accuracy == 1
    assert report.known_duplicates == 0
    assert report.incomplete_presented_as_complete == 0
    assert report.passes_release_gates


def test_accuracy_gate_fails_when_a_visible_card_is_missing() -> None:
    golden = GoldenBatch(
        visible_card_count=2,
        wagers=(GoldenWager(selection="ml yankees", stake=1000, odds=365),),
    )
    actual = ReconciliationResult(
        accepted=(
            AcceptedWagerDecision(
                wager=ParsedWager(selection="ML Yankees", stake=1000, odds=365),
                observation_ids=("only-card",),
            ),
        ),
    )

    report = evaluate_accuracy(golden, actual)

    assert report.accounting_rate == 0.5
    assert not report.passes_release_gates


def test_real_tigers_whitecaps_overlap_fixture_passes_release_gates() -> None:
    fixture = json.loads(
        (
            Path(__file__).parent
            / "fixtures"
            / "reconciliation"
            / "tigers-whitecaps-overlap.json"
        ).read_text(encoding="utf-8")
    )
    golden = GoldenBatch.model_validate(fixture["golden"])
    evidence = ReconciliationEvidence.model_validate(fixture["evidence"])

    result = WagerReconciler().reconcile(evidence)
    report = evaluate_accuracy(golden, result)

    assert report.passes_release_gates


def test_real_fanduel_thirteen_screenshot_fixture_passes_release_gates() -> None:
    fixture = json.loads(
        (
            Path(__file__).parent
            / "fixtures"
            / "reconciliation"
            / "fanduel-thirteen-screenshot-overlap.json"
        ).read_text(encoding="utf-8")
    )
    golden = GoldenBatch.model_validate(fixture["golden"])
    evidence = ReconciliationEvidence.model_validate(fixture["evidence"])

    result = WagerReconciler().reconcile(evidence)
    report = evaluate_accuracy(golden, result)

    assert len(result.accepted) == 10
    assert report.passes_release_gates
