import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from slipbot.models import CardDetailAudit, CardDetailCheck, ParsedBatch, ParsedWager
from slipbot.parser import BetslipParser, ParseError
from slipbot.reconciliation import AcceptedWagerDecision


def make_parser():
    return BetslipParser(object(), object(), "gpt-5.6-luna", "gpt-5.6-luna",
                         Path(__file__).parents[1] / "config/parser-contract.md")


def test_visual_audit_fixes_market_and_id_without_changing_stake_or_grade():
    async def run():
        parser = BetslipParser(object(), object(), "gpt-5.6-luna", "gpt-5.6-luna",
                               Path(__file__).parents[1] / "config/parser-contract.md")
        candidates = [ParsedWager(selection="atd kane", stake=25, odds=7270,
                                  bet_id="096f8493-7c87-11f1-9e73-319c8342b265", grade="N"),
                      ParsedWager(selection="atd kane", stake=10, odds=4995, grade="N"),
                      ParsedWager(selection="o0.5 france/morocco", stake=25, odds=1532)]
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection="anytime goalscorer kane", bet_id=None,
                            evidence="$25 +7270 footer not visible"),
            CardDetailCheck(candidate_index=1, selection="anytime goalscorer kane",
                            bet_id="096f8493-7c87-11f1-9e73-319c8342b265",
                            footer_stake=10, footer_odds=4995,
                            evidence="Footer immediately follows $10 +4995 card"),
            CardDetailCheck(candidate_index=2, selection="o0.5 morocco tt", bet_id=None,
                            evidence="Total Goals - Morocco"),
        ]))
        checked, _, _ = await parser._audit_card_details("batch", [Path("image.jpg")], candidates)
        assert checked[0].bet_id is None
        assert checked[1].bet_id == candidates[0].bet_id
        assert checked[2].selection == "o0.5 morocco tt"
        assert [(w.stake, w.odds, w.grade) for w in checked] == [
            (w.stake, w.odds, w.grade) for w in candidates
        ]
        assert candidates[0].selection == "atd kane"

    asyncio.run(run())


def test_audit_that_cannot_see_the_footer_keeps_the_first_reading():
    async def run():
        parser = make_parser()
        bet_id = "096f8493-7c87-11f1-9e73-319c8342b265"
        candidates = [ParsedWager(selection="ML ?", stake=25, odds=150, bet_id=bet_id,
                                  uncertain_fields=["selection"]),
                      ParsedWager(selection="ml duke", stake=10, odds=330)]
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection="ML ?", bet_id=None,
                            evidence="footer cropped"),
            CardDetailCheck(candidate_index=1, selection="ml duke", bet_id=None,
                            evidence="footer cropped"),
        ]))
        checked, _, _ = await parser._audit_card_details(
            "batch", [Path("a.jpg"), Path("b.jpg")], candidates, ocr_texts=["", ""])
        assert checked[0].bet_id == bet_id
        assert "selection" in checked[0].uncertain_fields

    asyncio.run(run())


def test_audit_recovers_distinct_ticket_missing_from_primary():
    async def run():
        parser = BetslipParser(object(), object(), "gpt-5.6-luna", "gpt-5.6-luna",
                               Path(__file__).parents[1] / "config/parser-contract.md")
        first = ParsedWager(selection="1-0 spain, 1-0 england", stake=25, odds=12975,
                            bet_id="7d7d6ff3-7c87-11f1-89f8-03dbbd437ab8")
        second = first.model_copy(update={"bet_id": "760cf6b3-7c87-11f1-83fd-1d8eeb6fc17f"})
        parser._request = AsyncMock(return_value=ParsedBatch(wagers=[first]))
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(
            cards=[CardDetailCheck(candidate_index=0, selection=first.selection,
                                   bet_id=first.bet_id, footer_stake=25, footer_odds=12975,
                                   evidence="First ticket's own footer")],
            missing_wagers=[second], card_order=[1, 0],
        ))
        result = await parser.parse("batch", [Path("one.jpg"), Path("two.jpg")])
        assert [w.bet_id for w in result.wagers] == [second.bet_id, first.bet_id]
        assert result.rejected == 0

    asyncio.run(run())


def test_footer_from_different_stake_or_odds_cannot_be_an_identity_key():
    async def run():
        parser = BetslipParser(object(), object(), "gpt-5.6-luna", "gpt-5.6-luna",
                               Path(__file__).parents[1] / "config/parser-contract.md")
        wager = ParsedWager(selection="ml 3w france, ml 3w belgium, ml 3w norway",
                            stake=500, odds=1700)
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=wager.selection,
                            bet_id="7d3c4333-7aec-11f1-a0d3-29f77ebc18ab",
                            footer_stake=200, footer_odds=1205,
                            evidence="Footer is under the previous match totals card"),
        ]))
        checked, _, _ = await parser._audit_card_details("batch", [Path("image.jpg")], [wager])
        assert checked[0].bet_id is None

    asyncio.run(run())


def test_conversion_preserves_separately_reconciled_no_id_tickets():
    wager = ParsedWager(selection="ml cubs", stake=200, odds=150)
    converted = BetslipParser._to_sheet_wagers([
        AcceptedWagerDecision(wager=wager, observation_ids=("first",)),
        AcceptedWagerDecision(wager=wager.model_copy(), observation_ids=("second",)),
    ])
    assert len(converted) == 2


def test_literal_market_labels_override_wrong_matchup_notation():
    async def run():
        parser = BetslipParser(object(), object(), "gpt-5.6-luna", "gpt-5.6-luna",
                               Path(__file__).parents[1] / "config/parser-contract.md")
        wager = ParsedWager(selection="o0.5 france/morocco, atd kane, o2.5 spain/belgium",
                            stake=25, odds=1532)
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=wager.selection, bet_id=None,
                            market_labels=["Total Goals - Morocco | France vs Morocco",
                                           "Anytime Goalscorer", "Total Goals"],
                            settlement_text="Lost", evidence="Printed card labels"),
        ]))
        checked, _, _ = await parser._audit_card_details("batch", [Path("image.jpg")], [wager])
        assert checked[0].selection == (
            "o0.5 morocco tt, anytime goalscorer kane, o2.5 spain/belgium")
        assert checked[0].grade == "N"
        assert checked[0].stake == 25 and checked[0].odds == 1532

    asyncio.run(run())


def test_ocr_footer_inventory_recovers_ticket_omitted_by_both_model_passes(monkeypatch):
    first_id = '4558dab3-7c87-11f1-89f8-03dbbd437ab8'
    second_id = '47356f13-7c87-11f1-8315-0d8a5bf31e1c'
    monkeypatch.setattr('slipbot.parser.screenshot_text',
                        lambda path: first_id if path.name == 'first.jpg' else second_id)

    async def run():
        parser = BetslipParser(object(), object(), 'gpt-5.6-luna', 'gpt-5.6-luna',
                               Path(__file__).parents[1] / 'config/parser-contract.md')
        first = ParsedWager(selection='first goalscorer yamal, first goalscorer bellingham',
                            stake=25, odds=10000, bet_id=first_id, grade='N')
        second = first.model_copy(update={'bet_id': second_id})
        parser._request = AsyncMock(side_effect=[ParsedBatch(wagers=[first]),
                                                ParsedBatch(wagers=[second])])
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=first.selection, bet_id=first_id,
                            footer_stake=25, footer_odds=10000, evidence='First footer only'),
        ]))
        result = await parser.parse('batch', [Path('first.jpg'), Path('second.jpg')])
        assert [w.bet_id for w in result.wagers] == [first_id, second_id]
        assert result.rejected == 0
        assert parser._request.await_count == 2

    asyncio.run(run())


def test_verified_footer_prevents_duplicate_across_overlapping_requests(monkeypatch):
    monkeypatch.setattr('slipbot.parser.screenshot_text', lambda path:
                        '14789e83-7c87-11f1-8315-Od8aSbf3ie1c')
    async def run():
        parser = BetslipParser(object(), object(), "gpt-5.6-luna", "gpt-5.6-luna",
                               Path(__file__).parents[1] / "config/parser-contract.md")
        wrong = "14789ee3-7c87-11f1-8315-0d8a5bf31e1c"
        correct = "14789e83-7c87-11f1-8315-0d8a5bf31e1c"
        selection = "1.5 phillies, o8 brewers/pirates, o10 yankees/nationals, ml royals"
        parser._request = AsyncMock(side_effect=[
            ParsedBatch(wagers=[ParsedWager(selection=selection, stake=300, odds=570,
                                            bet_id=identifier)])
            for identifier in (wrong, correct)
        ])
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=selection, bet_id=wrong,
                            footer_stake=300, footer_odds=570,
                            footer_image_index=0, footer_ordinal=0,
                            evidence="Footer printed under the $300 +570 card"),
        ]))
        result = await parser.parse("batch", [Path(f"image-{i}.jpg") for i in range(9)])
        assert len(result.wagers) == 1
        assert result.wagers[0].bet_id == correct
        assert result.rejected == 0
        assert result.audit["card_detail_audits"][0]["original"][0]["bet_id"] == wrong

    asyncio.run(run())


def test_null_audit_selection_keeps_original_reading_marked_uncertain():
    async def run():
        parser = make_parser()
        wager = ParsedWager(selection="ml 3w france, ml 3w belgium", stake=500, odds=320)
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=None, bet_id=None,
                            evidence="Second leg market unresolved"),
        ]))
        checked, _, _ = await parser._audit_card_details("batch", [], [wager], ocr_texts=[])
        assert checked[0].selection == wager.selection
        assert "selection" in checked[0].uncertain_fields
        [row] = BetslipParser._to_sheet_wagers(
            [AcceptedWagerDecision(wager=checked[0], observation_ids=("only",),
                                   notes={"selection": "selection unclear; check"})])
        assert row.selection == "ml 3w france, ml 3w belgium"

    asyncio.run(run())


def test_audit_parse_error_is_not_fatal_and_keeps_primary_readings(monkeypatch):
    monkeypatch.setattr("slipbot.parser.screenshot_text", lambda path: "")

    async def run():
        parser = make_parser()
        first = ParsedWager(selection="ml cubs", stake=200, odds=150,
                            bet_id="26309078033066608")
        second = ParsedWager(selection="ml mets", stake=300, odds=-120,
                             bet_id="26309078033066605")
        parser._request = AsyncMock(return_value=ParsedBatch(wagers=[first, second],
                                                             visible_card_count=2))
        # An audit that does not account for every candidate is malformed.
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=first.selection, bet_id=None,
                            evidence="only one card"),
        ]))
        result = await parser.parse("batch", [Path("one.jpg"), Path("two.jpg")])
        assert [w.bet_id for w in result.wagers] == [first.bet_id, second.bet_id]
        assert result.rejected == 0
        assert result.rejection_reasons == []
        [audit] = result.audit["card_detail_audits"]
        assert "did not account for every candidate" in audit["skipped"]

    asyncio.run(run())


def test_audit_request_failure_is_not_fatal(monkeypatch):
    monkeypatch.setattr("slipbot.parser.screenshot_text", lambda path: "")

    async def run():
        parser = make_parser()
        wager = ParsedWager(selection="ml cubs", stake=200, odds=150)
        parser._request = AsyncMock(return_value=ParsedBatch(wagers=[wager],
                                                             visible_card_count=1))
        parser._request_card_details = AsyncMock(side_effect=ParseError("timeout"))
        result = await parser.parse("batch", [Path("one.jpg"), Path("two.jpg")])
        assert [w.selection for w in result.wagers] == ["ml cubs"]
        assert result.audit["card_detail_audits"][0]["skipped"] == "timeout"

    asyncio.run(run())


def test_failed_footer_recovery_becomes_a_receipt_warning(monkeypatch):
    first_id = '4558dab3-7c87-11f1-89f8-03dbbd437ab8'
    second_id = '47356f13-7c87-11f1-8315-0d8a5bf31e1c'
    monkeypatch.setattr('slipbot.parser.screenshot_text',
                        lambda path: first_id if path.name == 'first.jpg' else second_id)

    async def run():
        parser = make_parser()
        first = ParsedWager(selection='ml cubs', stake=25, odds=150, bet_id=first_id)
        parser._request = AsyncMock(side_effect=[ParsedBatch(wagers=[first]),
                                                ParseError('recovery timed out')])
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=first.selection, bet_id=first_id,
                            footer_stake=25, footer_odds=150, evidence='First footer only'),
        ]))
        result = await parser.parse('batch', [Path('first.jpg'), Path('second.jpg')])
        assert [w.bet_id for w in result.wagers] == [first_id]
        assert result.rejection_reasons == ['Bet ID starting 47356f13: card not read']
        assert result.rejected == 1

    asyncio.run(run())


def test_footer_recovery_without_the_ticket_is_reported(monkeypatch):
    first_id = '4558dab3-7c87-11f1-89f8-03dbbd437ab8'
    second_id = '47356f13-7c87-11f1-8315-0d8a5bf31e1c'
    monkeypatch.setattr('slipbot.parser.screenshot_text',
                        lambda path: first_id if path.name == 'first.jpg' else second_id)

    async def run():
        parser = make_parser()
        first = ParsedWager(selection='ml cubs', stake=25, odds=150, bet_id=first_id)
        parser._request = AsyncMock(side_effect=[ParsedBatch(wagers=[first]), ParsedBatch()])
        parser._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0, selection=first.selection, bet_id=first_id,
                            footer_stake=25, footer_odds=150, evidence='First footer only'),
        ]))
        result = await parser.parse('batch', [Path('first.jpg'), Path('second.jpg')])
        assert result.rejection_reasons == ['Bet ID starting 47356f13: card not read']
        assert result.audit['footer_inventory_audits'][0]['matched'] == 0

    asyncio.run(run())
