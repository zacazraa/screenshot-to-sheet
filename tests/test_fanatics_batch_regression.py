import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from slipbot.models import CardDetailAudit, CardDetailCheck, ParsedBatch, ParsedWager
from slipbot.parser import BetslipParser


def parser():
    return BetslipParser(object(), object(), "gpt-5.6-luna", "gpt-5.6-luna",
                         Path(__file__).parents[1] / "config/parser-contract.md")


def test_album_continuation_reaches_model_with_its_parlay_header():
    async def run():
        instance = parser()
        paths = [Path("parlay-header.jpg"), Path("parlay-continuation.jpg")]

        async def request(batch_id, model, images, instructions):
            if images != paths:
                return ParsedBatch(rejected_items=1, rejected_details=[
                    "4-leg parlay: only 2/4 legs shown — expand and scroll all legs"
                ])
            return ParsedBatch(visible_card_count=1, wagers=[ParsedWager(
                selection="ml mirra andreeva, ml cabral/tracy, ml qinwen zheng, ml arevalo/pavic",
                stake=1000, odds=178, expected_leg_count=4,
            )])

        instance._request = AsyncMock(side_effect=request)
        instance._request_card_details = AsyncMock(return_value=CardDetailAudit(cards=[
            CardDetailCheck(candidate_index=0,
                            selection="ml mirra andreeva, ml cabral/tracy, ml qinwen zheng, "
                                      "ml arevalo/pavic", bet_id=None,
                            evidence="Four printed legs across the two views"),
        ]))
        result = await instance.parse("S-DD1643DB", paths)
        wagers, rejected, _ = result
        assert len(wagers) == 1
        assert wagers[0].odds == 178
        assert rejected == 0
        observations = result.audit["evidence"]["observations"]
        assert observations[0]["source"]["frame_end"] == 1

    asyncio.run(run())


def test_non_cash_wager_is_written_as_bonus_without_a_second_pass():
    async def run():
        instance = parser()
        bonus = ParsedWager(selection="ml smu mustangs", stake=3000, odds=-145,
                            is_cash=False, bet_id="26359584033006208", book_code="FAN",
                            event_date="9/5/26", evidence="Fanatics; $3,000 FanCash bonus bet")
        instance._request = AsyncMock(return_value=ParsedBatch(wagers=[bonus],
                                                               visible_card_count=1))
        wagers, rejected, reasons = await instance.parse("S-DD1643DB", [Path("smu.jpg")])
        assert len(wagers) == 1
        assert wagers[0].stake == 3000
        assert wagers[0].is_bonus
        assert wagers[0].bet_id == "26359584033006208"
        assert wagers[0].book is None
        assert wagers[0].book_name == "Fanatics (FAN)"
        assert rejected == 0 and reasons == []
        assert instance._request.await_count == 1

    asyncio.run(run())


def test_bonus_rejection_detail_is_reported_not_dropped():
    async def run():
        instance = parser()
        instance._request = AsyncMock(return_value=ParsedBatch(
            rejected_items=1,
            rejected_details=["Over 7.5 Cubs/Cardinals: only FanCash shown; no cash stake."],
            visible_card_count=1,
        ))
        wagers, rejected, reasons = await instance.parse("S-BONUS", [Path("bonus.jpg")])
        assert wagers == []
        assert rejected == 1
        assert reasons == ["Over 7.5 Cubs/Cardinals: only FanCash shown; no cash stake."]

    asyncio.run(run())


def test_fanatics_ids_are_identity_only_when_seventeen_digits():
    async def run():
        instance = parser()
        base = ParsedWager(selection="ml smu mustangs", stake=3000, odds=-145,
                           book_code="FAN", event_date="9/5/26")
        instance._request = AsyncMock(return_value=ParsedBatch(wagers=[
            base.model_copy(update={"bet_id": "26359584033006208"}),
            base.model_copy(update={"bet_id": "26359584033006205"}),
            base.model_copy(update={"bet_id": "2635958433300620"}),
        ], visible_card_count=3))
        wagers, _rejected, _reasons = await instance.parse("S-FAN-IDS", [Path("fan.jpg")])
        # Two valid distinct IDs are two tickets; a truncated ID is discarded
        # rather than written as if it were the ticket's reference.
        assert [w.bet_id for w in wagers] == ["26359584033006208", "26359584033006205", None]

    asyncio.run(run())
