import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from slipbot.database import Database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "test.sqlite3")

    def tearDown(self):
        self.database.close()
        self.temp.cleanup()

    def test_user_configuration(self):
        self.database.upsert_user(10, approved=True, role="user")
        self.database.upsert_user(10, prefix="QRS", skip_prefix=False, configured=True)
        user = self.database.get_user(10)
        self.assertEqual(user["prefix"], "QRS")
        self.assertEqual(user["approved"], 1)
        self.assertEqual(user["configured"], 1)

    def test_video_parse_cache_is_scoped_by_parser_version_and_settings(self):
        wagers = [{"selection": "ml orioles", "stake": "2000", "odds": 125}]
        self.database.put_video_parse_cache(
            "video-hash", "parser-v1", '[null,true]', wagers, 1, ["one issue"], 7
        )

        cached = self.database.get_video_parse_cache(
            "video-hash", "parser-v1", '[null,true]'
        )

        self.assertEqual(cached["wagers"], wagers)
        self.assertEqual(cached["rejected"], 1)
        self.assertEqual(cached["rejection_reasons"], ["one issue"])
        self.assertIsNone(
            self.database.get_video_parse_cache(
                "video-hash", "parser-v2", '[null,true]'
            )
        )
        self.assertIsNone(
            self.database.get_video_parse_cache(
                "video-hash", "parser-v1", '["QRS",false]'
            )
        )

    def test_pending_minus_is_atomically_assigned_and_consumed(self):
        media = Path(self.temp.name) / "upload.jpg"
        media.touch()
        self.database.set_pending_minus(10)
        self.database.create_batch("S-1", 10, "media", [media], False)
        self.assertTrue(self.database.assign_pending_minus_to_batch(10, "S-1"))
        self.assertFalse(self.database.get_pending_minus(10))
        self.assertEqual(self.database.get_batch("S-1")["minus"], 1)

    def test_pending_book_prefix_is_assigned_once_and_cleared_by_none(self):
        media = Path(self.temp.name) / "upload.jpg"
        media.touch()
        self.database.set_pending_book(10, "ABC")
        self.assertEqual(self.database.get_pending_book(10), "ABC")
        self.database.create_batch("S-1", 10, "media", [media], False)
        self.assertEqual(self.database.assign_pending_book_to_batch(10, "S-1"), "ABC")
        self.assertEqual(self.database.get_batch("S-1")["book_prefix"], "ABC")
        self.assertIsNone(self.database.get_pending_book(10))
        self.database.set_pending_book(10, "XYZ")
        self.database.set_pending_book(10, None)
        self.assertIsNone(self.database.get_pending_book(10))

    def test_a_caption_prefix_is_stored_on_the_batch(self):
        media = Path(self.temp.name) / "upload.jpg"
        media.touch()
        self.database.create_batch("S-2", 10, "media", [media], False, book_prefix="XYZ")
        self.assertEqual(self.database.get_batch("S-2")["book_prefix"], "XYZ")

    def test_live_and_minus_modes_replace_one_another(self):
        self.database.set_pending_minus(10)
        self.database.set_pending_live_ev(10)
        self.assertFalse(self.database.get_pending_minus(10))
        self.assertTrue(self.database.get_pending_live_ev(10))

        self.database.set_pending_minus(10)
        self.assertTrue(self.database.get_pending_minus(10))
        self.assertFalse(self.database.get_pending_live_ev(10))

    def test_pending_live_ev_is_atomically_assigned_and_consumed(self):
        media = Path(self.temp.name) / "upload.jpg"
        media.touch()
        self.database.set_pending_live_ev(10)
        self.database.create_batch("S-1", 10, "media", [media], False)
        self.assertTrue(self.database.assign_pending_live_ev_to_batch(10, "S-1"))
        self.assertFalse(self.database.get_pending_live_ev(10))
        self.assertEqual(self.database.get_batch("S-1")["live_ev"], 1)

    def test_a_group_upload_gets_its_receipt_in_the_group(self):
        self.database.create_batch("S-G", 10, "media", [], False, chat_id=-100)
        self.database.update_batch("S-G", status="complete", notification_text="receipt")
        recipients = {item["recipient"] for item in self.database.pending_notifications()}
        self.assertEqual(recipients, {-100} | self.database.admin_ids())

    def test_stale_pending_mode_expires_and_is_dropped(self):
        media = Path(self.temp.name) / "upload.jpg"
        media.touch()
        self.database.set_pending_live_ev(10)
        stale = (datetime.now(UTC) - timedelta(minutes=31)).isoformat()
        with self.database.transaction() as conn:
            conn.execute("UPDATE pending_live_ev SET updated_at=?", (stale,))
        self.assertFalse(self.database.get_pending_live_ev(10))
        self.database.create_batch("S-1", 10, "media", [media], False)
        self.assertFalse(self.database.assign_pending_live_ev_to_batch(10, "S-1"))
        self.assertEqual(self.database.get_batch("S-1")["live_ev"], 0)
        count = self.database._connection.execute(
            "SELECT COUNT(*) FROM pending_live_ev").fetchone()[0]
        self.assertEqual(count, 0)

    def test_unconfirmed_writes_are_planned_wagers_for_duplicate_checks(self):
        self.database.create_batch("S-1", 10, "media", [], False)
        self.database.update_batch("S-1", status="writing", rows=[40, 41],
                                   payload=[{"selection": "a"}, {"selection": "b"}])
        self.database.create_batch("S-2", 10, "media", [], False)
        self.database.update_batch("S-2", status="complete", rows=[42],
                                   payload=[{"selection": "c"}])
        self.assertEqual(self.database.planned_wagers("zac"),
                         [(40, {"selection": "a"}), (41, {"selection": "b"})])

    def test_duplicates_are_stored_with_the_batch(self):
        self.database.create_batch("S-1", 10, "media", [], False)
        self.database.update_batch("S-1", status="writing", duplicates=["ml a → row 9"])
        self.database.update_batch("S-1", status="complete")
        batch = self.database.get_batch("S-1")
        self.assertEqual(batch["duplicates"], ["ml a → row 9"])
        self.assertEqual(batch["target_sheet"], "zac")

    def test_batch_payload_survives_recovery_read(self):
        media = Path(self.temp.name) / "upload.jpg"
        media.touch()
        self.assertTrue(self.database.create_batch("S-1", 10, "media", [media], False))
        payload = [{"selection": "ML Yankees", "stake": "10.00"}]
        self.database.update_batch("S-1", status="writing", rows=[123], payload=payload)
        batch = self.database.recoverable_batches()[0]
        self.assertEqual(batch["rows"], [123])
        self.assertEqual(batch["payload"], payload)
        self.assertEqual(batch["media_paths"], [str(media)])

    def test_budget_held_batch_with_media_is_recoverable_after_restart(self):
        media = Path(self.temp.name) / "held-video.mp4"
        media.touch()
        self.database.create_batch("S-HELD", 10, "media", [media], True)
        self.database.update_batch(
            "S-HELD",
            status="budget_hold",
            error="Monthly AI budget would be exceeded; batch remains queued.",
        )

        recovered = self.database.recoverable_batches()

        self.assertEqual([batch["batch_id"] for batch in recovered], ["S-HELD"])
        self.assertEqual(recovered[0]["media_paths"], [str(media)])

    def test_cleanup_removes_raw_details_but_keeps_aggregate_result(self):
        media = Path(self.temp.name) / "upload.jpg"
        media.touch()
        self.database.create_batch("S-OLD", 10, "secret-media-hash", [media], False)
        self.database.update_batch(
            "S-OLD",
            status="complete",
            rows=[123],
            added=1,
            payload=[{"bet_id": "SPORTSBOOK-SECRET", "selection": "ML Yankees"}],
        )
        old = (datetime.now(UTC) - timedelta(days=8)).isoformat()
        self.database._connection.execute(
            "UPDATE batches SET created_at=? WHERE batch_id='S-OLD'", (old,)
        )
        self.database._connection.commit()
        self.database.cleanup(7)
        batch = self.database.get_batch("S-OLD")
        self.assertIsNone(batch["media_key"])
        self.assertEqual(batch["media_paths"], [])
        self.assertIsNone(batch["payload"])
        self.assertEqual(batch["rows"], [123])
        self.assertEqual(batch["added"], 1)

    def test_daily_backup_is_consistent_and_prunes_expired_copies(self):
        media = Path(self.temp.name) / "upload.jpg"
        media.touch()
        self.database.create_batch("S-BACKUP", 10, "media", [media], False)
        backup_dir = Path(self.temp.name) / "backups"
        now = datetime(2026, 8, 13, tzinfo=UTC)
        expired = backup_dir / "slipbot-2026-07-01.sqlite3"
        backup_dir.mkdir()
        expired.touch()

        destination = self.database.backup_daily(backup_dir, now=now)

        self.assertTrue(destination.is_file())
        self.assertFalse(expired.exists())
        backup = Database(destination)
        try:
            self.assertEqual(backup.get_batch("S-BACKUP")["status"], "queued")
        finally:
            backup.close()


if __name__ == "__main__":
    unittest.main()
