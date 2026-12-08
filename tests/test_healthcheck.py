import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from slipbot.database import Database
from slipbot.healthcheck import HealthChecker


def _checker(database):
    return HealthChecker(database, telegram_probe=lambda: True,
                         free_bytes=lambda: 10 * 1024**3)


class HealthCheckerTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "slipbot.sqlite3")

    def tearDown(self):
        self.database.close()
        self.temp.cleanup()

    def test_unknown_write_outcome_needs_attention_but_does_not_fail(self):
        self.database.create_batch("S-UNKNOWN", 10, "media", [], False)
        self.database.update_batch("S-UNKNOWN", status="unknown_write_outcome")
        self.database.set_setting("worker_heartbeat", str(time.time()))
        report = _checker(self.database).check()
        self.assertTrue(report.ok)
        self.assertIn("1 unknown Google Sheets write outcome", report.attention)

    def test_healthy_dependencies_and_fresh_heartbeat_pass(self):
        self.database.set_setting("worker_heartbeat", str(time.time()))
        report = _checker(self.database).check()
        self.assertTrue(report.ok)
        self.assertEqual(report.failures, [])
        self.assertEqual(report.attention, [])

    def test_missing_old_or_pre_restart_heartbeat_fails(self):
        self.assertIn("worker heartbeat missing", _checker(self.database).check().failures)
        now = time.time()
        self.database.set_setting("worker_heartbeat", str(now - 600))
        self.assertFalse(_checker(self.database).check(now=now).ok)
        self.database.set_setting("worker_heartbeat", str(now - 5))
        self.assertTrue(_checker(self.database).check(now=now).ok)
        self.assertIn("worker has not started since the restart",
                      _checker(self.database).check(since=now, now=now).failures)


if __name__ == "__main__":
    unittest.main()
