"""Prevent the signed-odds contradiction observed in batch S-115869CE."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from slipbot.models import CardDetailAudit, CardDetailCheck, ParsedWager, TargetField
from slipbot.parser import BetslipParser
from slipbot.reconciliation import (
    ObservationSource,
    ReconciliationEvidence,
    WagerObservation,
    WagerReconciler,
)


def to_sheet(*wagers: ParsedWager):
    source = ObservationSource(
        source_id="chunk-1-screenshot", kind="screenshot", ordinal=0, frame_start=0, frame_end=0,
    )
    result = WagerReconciler().reconcile(ReconciliationEvidence(observations=tuple(
        WagerObservation(observation_id=f"wager-{index}", source=source, wager=wager)
        for index, wager in enumerate(wagers)
    )))
    return BetslipParser._to_sheet_wagers(result.accepted)


@pytest.mark.parametrize(('selection', 'stake', 'odds'), [
    ('ml pirates', 3000, 165), ('ml dodgers', 5000, 175),
])
def test_negative_odds_in_evidence_cannot_be_delivered_as_confident_positive(
    selection, stake, odds,
):
    wager = ParsedWager(selection=selection, stake=stake, odds=odds,
                        evidence=f'Fanatics Sportsbook; explicit Money Line odds -{odds}.')
    [row] = to_sheet(wager)
    assert row.notes['odds'] == 'odds unclear; check'
    assert TargetField.ODDS in row.uncertain_fields
    assert row.flagged


@pytest.mark.parametrize('odds', [-165, 165])
def test_consistent_signed_odds_are_preserved(odds):
    wager = ParsedWager(selection='ml pirates', stake=3000, odds=odds,
                        evidence=f'Explicit Money Line odds {odds:+d}.')
    [row] = to_sheet(wager)
    assert row.odds == odds
    assert 'odds' not in row.notes
    assert TargetField.ODDS not in row.uncertain_fields


def test_parlay_leg_odds_do_not_override_final_odds():
    wager = ParsedWager(selection='ml pirates, ml dodgers', stake=3000, odds=165,
                        expected_leg_count=2, evidence='Pirates Money Line odds -165.')
    [row] = to_sheet(wager)
    assert row.odds == 165
    assert 'odds' not in row.notes


def test_independent_audit_sign_disagreement_flags_the_odds():
    async def run():
        parser = BetslipParser(object(), object(), 'gpt-5.6-luna', 'gpt-5.6-luna',
                               Path(__file__).parents[1] / 'config/parser-contract.md')
        wager = ParsedWager(selection='ml pirates', stake=3000, odds=165)
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=wager.selection, bet_id=None,
                            footer_stake=3000, footer_odds=-165, evidence='Visible -165'),
        ]))
        checked, _, _ = await parser._audit_card_details('test', [], [wager], ocr_texts=[])
        assert 'odds' in checked[0].uncertain_fields
        [row] = to_sheet(*checked)
        assert row.notes['odds'] == 'odds unclear; check'
        assert TargetField.ODDS in row.uncertain_fields
    asyncio.run(run())
