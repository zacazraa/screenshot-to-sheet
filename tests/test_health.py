import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from slipbot.database import Database
from slipbot.health import database_health


class HealthTests(unittest.TestCase):
    def test_database_health_reports_stale_and_budget_held_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database_path = root / "slipbot.sqlite3"
            media = root / "media.jpg"
            media.touch()
            database = Database(database_path)
            database.create_batch("S-STALE", 10, "one", [media], False)
            database.create_batch("S-HELD", 10, "two", [media], False)
            database.update_batch("S-HELD", status="budget_hold")
            old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
            database._connection.execute(
                "UPDATE batches SET updated_at=? WHERE batch_id='S-STALE'", (old,)
            )
            database._connection.commit()
            database.close()

            report = database_health(database_path)

            self.assertEqual(report["database"], "ok")
            self.assertEqual([item["batch_id"] for item in report["stale_batches"]], ["S-STALE"])
            self.assertEqual([item["batch_id"] for item in report["budget_holds"]], ["S-HELD"])


if __name__ == "__main__":
    unittest.main()
