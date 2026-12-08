import tempfile
import unittest
from pathlib import Path

from slipbot.budget import BudgetExceeded, BudgetManager
from slipbot.database import Database


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "test.sqlite3")

    def tearDown(self):
        self.database.close()
        self.temp.cleanup()

    def test_cost_calculation(self):
        micros = BudgetManager.calculate_micros("gpt-5.4-nano", 1_000_000, 1_000_000)
        self.assertEqual(micros, 1_450_000)

    def test_limit(self):
        manager = BudgetManager(self.database, monthly_limit_cents=1)
        with self.assertRaises(BudgetExceeded):
            manager.assert_available(10_001)

    def test_concurrent_estimates_are_reserved_atomically(self):
        manager = BudgetManager(self.database, monthly_limit_cents=1)

        reservation = manager.reserve("S-ONE", 6_000)

        with self.assertRaises(BudgetExceeded):
            manager.reserve("S-TWO", 5_000)
        manager.cancel(reservation)
        replacement = manager.reserve("S-TWO", 5_000)
        manager.cancel(replacement)


if __name__ == "__main__":
    unittest.main()
