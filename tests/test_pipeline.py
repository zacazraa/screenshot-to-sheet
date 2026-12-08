import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_sheets import _FakeService

from slipbot.database import Database
from slipbot.media import Frame
from slipbot.models import SheetWager
from slipbot.runtime_lock import RuntimeLock
from slipbot.service import Submission, WagerService
from slipbot.sheets import GoogleSheetsWriter, SheetConflict, WriteResult


def wager(selection='ml yankees', **fields):
    return SheetWager(event_date='9/6/26', book=None, selection=selection,
                      stake=100, odds=110, **fields)


def database_at(root):
    db = Database(root / 'db.sqlite3')
    return db


def test_only_one_runtime_can_own_an_installation(tmp_path):
    first = RuntimeLock(tmp_path / 'runtime.lock')
    try:
        with pytest.raises(RuntimeError, match='already owns'):
            RuntimeLock(tmp_path / 'runtime.lock')
    finally:
        first.close()
    RuntimeLock(tmp_path / 'runtime.lock').close()




def test_reserved_row_is_not_allocated_to_a_second_batch(tmp_path):
    async def run():
        db = database_at(tmp_path)
        try:
            api = _FakeService()
            writer = GoogleSheetsWriter(api, 'mock', 'Sam Wagers')
            WagerService(db, None, None, writer, 7, AsyncMock())
            db.create_batch('A', 10, 'a', [], False)
            db.update_batch(
                'A', status='writing', rows=[3],
                payload=[wager().model_dump(mode='json')]
            )
            assert (await writer.write_many([wager('ml mets')])).rows == [4]
        finally:
            db.close()
    asyncio.run(run())


def test_recovery_checks_all_rows_before_changing_any(tmp_path):
    async def run():
        api = _FakeService()
        writer = GoogleSheetsWriter(api, 'mock', 'Sam Wagers')
        await writer._locked_call(writer._replace_many_sync, [4], [wager('ml mets')])
        calls = len(api.api.batch_calls)
        with pytest.raises(SheetConflict):
            await writer.recover_many([3, 4], [wager(), wager()])
        assert len(api.api.batch_calls) == calls
        assert (3, 3) not in api.api.cells
    asyncio.run(run())


def test_canceling_a_write_holds_lock_until_thread_finishes():
    async def run():
        writer = GoogleSheetsWriter(_FakeService(), 'mock', 'Sam Wagers')
        started, release, second_started = threading.Event(), threading.Event(), threading.Event()

        def first_write():
            started.set()
            release.wait(2)

        first = asyncio.create_task(writer._locked_call(first_write))
        await asyncio.to_thread(started.wait, 1)
        first.cancel()
        second = asyncio.create_task(writer._locked_call(second_started.set))
        try:
            await asyncio.sleep(0.01)
            assert not second_started.is_set()
        finally:
            release.set()
            await asyncio.gather(first, second, return_exceptions=True)
        assert second_started.is_set()
    asyncio.run(run())


def test_two_batches_parse_concurrently_and_deliver_in_admission_order(tmp_path):
    async def run():
        db = database_at(tmp_path)
        frames = tmp_path / 'frames'
        frames.mkdir()
        both_started, release_first = asyncio.Event(), asyncio.Event()
        entered, delivered = [], []

        async def parse(batch_id, *args, **kwargs):
            entered.append(batch_id)
            if len(entered) == 2:
                both_started.set()
            if batch_id == 'A':
                await release_first.wait()
            return [wager(f'ml {batch_id}')], 0, []

        async def write(wagers, on_plan):
            delivered.append(wagers[0].selection)
            row = len(delivered) + 2
            on_plan([row], wagers)
            return WriteResult(rows=[row], written=wagers)

        service = WagerService(
            db, SimpleNamespace(work_dir=frames, prepare_images=lambda paths: [
                Frame(path, path.name, 1.0) for path in paths
            ]), SimpleNamespace(parse=AsyncMock(side_effect=parse)),
            SimpleNamespace(write_many=AsyncMock(side_effect=write)), 7, AsyncMock(),
        )
        service.start()
        try:
            for batch_id in ('A', 'B'):
                path = tmp_path / f'{batch_id}.jpg'
                path.write_bytes(batch_id.encode())
                assert await service.submit(Submission(batch_id, 10, [path]))
            await asyncio.wait_for(both_started.wait(), 1)
            assert delivered == []
            release_first.set()
            await asyncio.wait_for(service.queue.join(), 1)
            assert delivered == ['ml A', 'ml B']
            assert db.get_batch('B')['status'] == 'complete'
        finally:
            release_first.set()
            await service.stop()
            db.close()
    asyncio.run(run())


def test_saved_parse_is_delivered_without_media_or_another_model_call(tmp_path):
    async def run():
        db = database_at(tmp_path)
        try:
            db.create_batch('A', 10, 'a', [tmp_path / 'expired.jpg'], False)
            db.update_batch('A', status='parsed', payload=[wager().model_dump(mode='json')])
            parser = SimpleNamespace(parse=AsyncMock())
            writer = SimpleNamespace(write_many=AsyncMock(
                return_value=WriteResult(rows=[3], written=[wager()])))
            service = WagerService(db, None, parser, writer, 7, AsyncMock())
            await service._process(Submission('A', 10, [tmp_path / 'expired.jpg']))
            parser.parse.assert_not_awaited()
            assert db.get_batch('A')['status'] == 'complete'
        finally:
            db.close()
    asyncio.run(run())


def test_identical_bets_in_one_upload_are_written_once_and_reported(tmp_path):
    async def run():
        db = database_at(tmp_path)
        try:
            writer = SimpleNamespace(write_many=AsyncMock(
                return_value=WriteResult(rows=[3], written=[wager()])))
            parser = SimpleNamespace(parse=AsyncMock(return_value=([wager(), wager()], 0, [])))
            media = SimpleNamespace(prepare_images=lambda paths: [Frame(paths[0], 'one', 1)])
            image = tmp_path / 'one.jpg'
            image.write_bytes(b'one')
            db.create_batch('A', 10, 'one', [image], False)
            callback = AsyncMock()
            service = WagerService(db, media, parser, writer, 7, callback)
            await service._process(Submission('A', 10, [image]))
            assert len(writer.write_many.await_args.args[0]) == 1
            outcome = callback.await_args.args[1]
            assert 'repeated in this upload' in outcome.receipt()
        finally:
            db.close()
    asyncio.run(run())


def test_unknown_requests_are_settled_once_and_do_not_block_next_month(tmp_path):
    db = database_at(tmp_path)
    try:
        assert db.reserve_ai_budget('R', 'A', 1000, 2000)
        db.recover_ai_reservations()
        db.recover_ai_reservations()
        assert db.stale_ai_reservation_count(0) == 0
        assert db.monthly_cost_micros() == 1000
    finally:
        db.close()


def test_unknown_write_retry_does_not_deliver_a_completed_batch_again(tmp_path):
    async def run():
        db = database_at(tmp_path)
        try:
            db.create_batch('A', 10, 'a', [], False)
            db.update_batch('A', status='complete', rows=[3],
                            payload=[wager().model_dump(mode='json')])
            writer = SimpleNamespace(recover_many=AsyncMock())
            callback = AsyncMock()
            service = WagerService(db, None, None, writer, 7, callback)
            await service._resume_sheet_delivery(Submission('A', 10, []))
            writer.recover_many.assert_not_awaited()
            callback.assert_not_awaited()
        finally:
            db.close()
    asyncio.run(run())




def test_cached_response_reuses_model_work_and_preserves_usage(tmp_path):
    from slipbot.budget import BudgetManager
    from slipbot.models import ParsedBatch, ParsedWager
    from slipbot.parser import BetslipParser

    async def run():
        db = database_at(tmp_path)
        try:
            response = SimpleNamespace(
                output_parsed=ParsedBatch(wagers=[ParsedWager(selection='ml yankees', stake=100,
                                                              odds=110)], visible_card_count=1),
                usage=SimpleNamespace(input_tokens=100, output_tokens=20),
            )
            client = SimpleNamespace(
                responses=SimpleNamespace(parse=AsyncMock(return_value=response))
            )
            contract = tmp_path / 'contract.md'
            contract.write_text('fixture')
            image = tmp_path / 'image.jpg'
            image.write_bytes(b'fixture')
            parser = BetslipParser(client, BudgetManager(db, 500), 'gpt-5.6-luna',
                                    'gpt-5.6-luna', contract)
            parser.request_cache = db
            await parser._request('A', 'gpt-5.6-luna', [image])
            cost = db.monthly_cost_micros()
            await parser._request('B', 'gpt-5.6-luna', [image])
            assert client.responses.parse.await_count == 1
            assert db.monthly_cost_micros() == cost
            assert client.responses.parse.await_args.kwargs['max_output_tokens'] == 12_000
        finally:
            db.close()
    asyncio.run(run())
