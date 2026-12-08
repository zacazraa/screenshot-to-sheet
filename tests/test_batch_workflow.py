import asyncio
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

from slipbot.database import Database
from slipbot.media import Frame
from slipbot.messages import text_pages
from slipbot.models import SheetWager
from slipbot.service import Submission, WagerService
from slipbot.sheets import WriteResult


def test_long_unicode_receipt_is_lossless_and_bounded(tmp_path):
    text = "Card 🏆: " + "🏀 long selection\n" * 900
    pages = text_pages(text)
    assert "".join(pages) == text
    assert all(len(page.encode("utf-16-le")) // 2 <= 3500 for page in pages)
    database = Database(tmp_path / "db.sqlite3")
    try:
        database.create_batch("S-LONG", 1, "media", [], False)
        database.update_batch("S-LONG", status="complete", notification_text=text)
        pending = database.pending_notifications()
        assert "".join(item["message"] for item in pending) == text
        database.delivered_notification(pending[0]["notification_id"])
        assert len(database.pending_notifications()) == len(pages) - 1
    finally:
        database.close()




def test_recent_batches_are_scoped_to_owner(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    try:
        database.create_batch("A", 1, "a", [], False)
        database.create_batch("B", 2, "b", [], False)
        assert [row["batch_id"] for row in database.recent_batches(1)] == ["A"]
    finally:
        database.close()


def test_online_backup_can_restore_batches_and_pending_receipts(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    try:
        database.create_batch("S-RESTORE", 1, "media", [], False)
        database.update_batch("S-RESTORE", status="complete", notification_text="receipt")
        backup_path = database.backup_daily(tmp_path / "backups")
        restored = Database(backup_path)
        try:
            assert restored.get_batch("S-RESTORE")["status"] == "complete"
            assert restored.pending_notifications()[0]["message"] == "receipt"
            assert restored._connection.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            restored.close()
        assert not list((tmp_path / "backups").glob("*.tmp"))
    finally:
        database.close()




def test_retention_keeps_held_media_and_frames_but_removes_expired_unused_files(tmp_path):
    database = Database(tmp_path / "db.sqlite3")
    try:
        uploads = tmp_path / "media"
        frames = tmp_path / "frames"
        uploads.mkdir()
        (frames / "S-HELD").mkdir(parents=True)
        protected = [uploads / "held.jpg", frames / "S-HELD" / "frame-1.jpg"]
        unused = uploads / "unused.jpg"
        for path in [*protected, unused]:
            path.write_bytes(b"image")
            os.utime(path, (time.time() - 10 * 86400,) * 2)
        database.create_batch("S-HELD", 1, "media", [protected[0]], False)
        database.update_batch("S-HELD", status="budget_hold")
        service = WagerService(
            database, SimpleNamespace(work_dir=frames), None, None, 7, AsyncMock(),
        )
        service.cleanup_media(uploads)
        service.cleanup_media(frames)
        assert all(path.exists() for path in protected)
        assert not unused.exists()
    finally:
        database.close()


def test_sustained_batch_load_keeps_every_row_and_receipt(tmp_path):
    async def run():
        database = Database(tmp_path / "db.sqlite3")
        written = []
        active_writers = 0

        async def parse(batch_id, *args, **kwargs):
            await asyncio.sleep(0)
            return [SheetWager(event_date=None, book=None,
                               selection=f"ml team {batch_id} {index}", stake=10, odds=120)
                    for index in range(20)], 0, []

        async def write(wagers, on_plan):
            nonlocal active_writers
            active_writers += 1
            assert active_writers == 1
            rows = list(range(len(written) + 3, len(written) + len(wagers) + 3))
            on_plan(rows, wagers)
            await asyncio.sleep(0)
            written.extend(wagers)
            active_writers -= 1
            return WriteResult(rows=rows, written=wagers)

        frames = tmp_path / "frames"
        frames.mkdir()
        service = WagerService(
            database, SimpleNamespace(work_dir=frames, prepare_images=lambda paths: [
                Frame(path, path.name, 1) for path in paths
            ]), SimpleNamespace(parse=parse), SimpleNamespace(write_many=write),
            7, AsyncMock(), max_queue_size=40, max_queued_batches_per_user=40,
        )
        service.start()
        try:
            for index in range(30):
                path = tmp_path / f"{index}.jpg"
                path.write_bytes(str(index).encode())
                assert await service.submit(Submission(f"S-{index}", 1, [path]))
            await asyncio.wait_for(service.queue.join(), 15)
            assert len(written) == 600, database.get_batch("S-0")["error"]
            assert len({wager.selection for wager in written}) == 600
            assert database.batch_status_counts() == {"complete": 30}
            assert len(database.pending_notifications()) == 30
        finally:
            await service.stop()
            database.close()

    asyncio.run(run())
