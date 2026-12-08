import asyncio
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from slipbot.database import Database
from slipbot.health import attention_items, database_health
from slipbot.healthcheck import HealthChecker
from slipbot.models import ParsedBatch
from slipbot.reconciliation import (
    ObservationSource,
    ReconciliationEvidence,
    WagerObservation,
    WagerReconciler,
)
from slipbot.service import WagerService
from slipbot.telegram_app import TelegramController


@pytest.mark.parametrize("stake", [-1, "nan", "garbled", "inf"])
def test_bad_model_stake_is_blank_and_noted_without_losing_neighbours(stake):
    batch = ParsedBatch.model_validate({"visible_card_count": 2, "wagers": [
        {"selection": "ML Yankees", "stake": stake, "odds": 120},
        {"selection": "ML Brewers", "stake": 100, "odds": 150},
    ]})
    source = ObservationSource(source_id="image", kind="screenshot", ordinal=0)
    result = WagerReconciler().reconcile(ReconciliationEvidence(observations=tuple(
        WagerObservation(observation_id=str(i), source=source, wager=wager)
        for i, wager in enumerate(batch.wagers)
    )))
    assert len(result.accepted) == 2
    yankees, brewers = (decision for decision in result.accepted)
    assert yankees.wager.stake is None
    assert yankees.notes["stake"] == "stake not visible"
    assert brewers.wager.stake == 100
    assert "stake" not in brewers.notes


def test_completion_and_receipt_commit_together_and_survive_restart(tmp_path):
    path = tmp_path / "db.sqlite3"
    database = Database(path)
    database.create_batch("S-RECEIPT", 1, "media", [], False)
    database._connection.execute(
        "CREATE TRIGGER fail_receipt BEFORE INSERT ON notifications "
        "BEGIN SELECT RAISE(ABORT, 'simulated storage failure'); END"
    )
    database._connection.commit()
    with pytest.raises(sqlite3.IntegrityError, match="simulated"):
        database.update_batch("S-RECEIPT", status="complete", notification_text="done")
    assert database.get_batch("S-RECEIPT")["status"] == "queued"
    assert not database.pending_notifications()
    database._connection.execute("DROP TRIGGER fail_receipt")
    database._connection.commit()
    database.update_batch("S-RECEIPT", status="complete", notification_text="done")
    database.close()
    reopened = Database(path)
    try:
        assert reopened.get_batch("S-RECEIPT")["status"] == "complete"
        assert reopened.pending_notifications()[0]["message"] == "done"
    finally:
        reopened.close()


def test_receipt_flushes_serialize_and_retry_only_failed_recipients(tmp_path):
    async def run():
        database = Database(tmp_path / "db.sqlite3")
        try:
            database.enqueue_notification("one", 1, "first")
            database.enqueue_notification("two", 2, "second")
            sent = []
            failed = False

            async def send(recipient, message):
                nonlocal failed
                await asyncio.sleep(0)
                if recipient == 2 and not failed:
                    failed = True
                    raise OSError("temporary outage")
                sent.append((recipient, message))

            controller = TelegramController(SimpleNamespace(), database)
            controller.application = SimpleNamespace(bot=SimpleNamespace(send_message=send))
            await asyncio.gather(controller.flush_notifications(), controller.flush_notifications())
            # The failed receipt backs off instead of being hammered.
            assert sent == [(1, "first")]
            assert database.pending_notifications() == []
            with database.transaction() as conn:
                conn.execute("UPDATE notifications SET next_attempt_at=''")
            await controller.flush_notifications()
            assert sent == [(1, "first"), (2, "second")]
            assert database.pending_notifications() == []
        finally:
            database.close()

    asyncio.run(run())


def test_receipts_to_blocked_chats_are_dropped(tmp_path):
    from telegram.error import Forbidden

    async def run():
        database = Database(tmp_path / "db.sqlite3")
        try:
            database.enqueue_notification("one", 1, "first")
            database.enqueue_notification("two", 2, "second")
            sent = []

            async def send(recipient, message):
                if recipient == 1:
                    raise Forbidden("bot was blocked by the user")
                sent.append(recipient)

            controller = TelegramController(SimpleNamespace(), database)
            controller.application = SimpleNamespace(bot=SimpleNamespace(send_message=send))
            await controller.flush_notifications()
            assert sent == [2]
            count = database._connection.execute(
                "SELECT COUNT(*) FROM notifications").fetchone()[0]
            assert count == 0
        finally:
            database.close()

    asyncio.run(run())






def test_stuck_work_is_reported_but_never_blocks_a_deploy(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    try:
        for status in ("parsed", "delivery_conflict", "budget_hold"):
            database.create_batch(status, 1, status, [], False)
            database.update_batch(status, status=status)
        database._connection.execute(
            "UPDATE batches SET updated_at=? WHERE status='parsed'",
            ((datetime.now(UTC) - timedelta(hours=1)).isoformat(),),
        )
        database._connection.commit()
        database.set_setting("worker_heartbeat", str(time.time()))
        expected = attention_items(database_health(database.path))
        report = HealthChecker(database, telegram_probe=lambda: True,
                               free_bytes=lambda: 10 * 1024**3).check()
        assert report.attention == expected
        assert len(expected) == 3
        assert report.ok
    finally:
        database.close()


def test_backup_failure_does_not_skip_cleanup_or_receipt_retry(tmp_path):
    async def run():
        database = SimpleNamespace(
            set_setting=Mock(), recoverable_batches=lambda: [],
            backup_daily=Mock(side_effect=OSError("backup unavailable")), cleanup=Mock(),
        )
        service = WagerService(database, SimpleNamespace(work_dir=tmp_path / "frames"),
                               SimpleNamespace(), SimpleNamespace(), 7, AsyncMock())
        service.maintenance_callback = AsyncMock()
        service.cleanup_media = Mock()
        await service._maintenance_cycle()
        database.cleanup.assert_called_once_with(7)
        assert service.cleanup_media.call_count == 2
        service.maintenance_callback.assert_awaited_once()

    asyncio.run(run())


def test_duplicate_uploads_own_separate_files_and_disk_pressure_blocks_download(tmp_path):
    async def run():
        paths = []

        async def download(path):
            paths.append(path)
            path.write_bytes(b"same image")

        file = SimpleNamespace(
            file_unique_id="same", download_to_drive=AsyncMock(side_effect=download),
        )
        message = SimpleNamespace(
            photo=[SimpleNamespace(file_size=10, get_file=AsyncMock(return_value=file))],
            video=None, document=None, caption=None, media_group_id=None,
            reply_text=AsyncMock(),
        )
        update = SimpleNamespace(effective_user=SimpleNamespace(id=1), effective_message=message)
        controller = TelegramController(SimpleNamespace(
            data_dir=tmp_path, max_submissions_per_minute=10, max_upload_bytes=100,
        ), SimpleNamespace(get_pending_minus=lambda _user: False,
                           get_pending_live_ev=lambda _user: False,
                           get_pending_book=lambda _user: None))
        # Exercise admission and downloading without involving parser/model calls.
        controller._queue_submission = AsyncMock(return_value=True)
        with patch("slipbot.telegram_app.shutil.disk_usage",
                   return_value=SimpleNamespace(free=10 * 1024**3)):
            await controller.media(update, SimpleNamespace())
            await controller.media(update, SimpleNamespace())
        assert len(set(paths)) == 2
        assert all(path.read_bytes() == b"same image" for path in paths)
        with patch("slipbot.telegram_app.shutil.disk_usage",
                   return_value=SimpleNamespace(free=0)):
            await controller.media(update, SimpleNamespace())
        assert len(paths) == 2

    asyncio.run(run())
