import csv
import json
import tempfile
import unittest
from pathlib import Path

from slipbot.evaluation import score


class EvaluationTests(unittest.TestCase):
    def test_missing_actual_rows_cannot_pass_accuracy_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            expected = root / "expected.csv"
            actual = root / "actual.json"
            with expected.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(
                    handle,
                    fieldnames=("event_date", "book", "selection", "stake", "odds"),
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "event_date": "7/31/26",
                        "book": "QRS-DK",
                        "selection": "yankees ml",
                        "stake": "100",
                        "odds": "-110",
                    }
                )
                writer.writerow(
                    {
                        "event_date": "7/31/26",
                        "book": "QRS-DK",
                        "selection": "mets ml",
                        "stake": "100",
                        "odds": "-110",
                    }
                )
            actual.write_text(
                json.dumps(
                    {
                        "wagers": [
                            {
                                "event_date": "7/31/26",
                                "book": "QRS-DK",
                                "selection": "yankees ml",
                                "stake": "100",
                                "odds": "-110",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            result = score(expected, actual)
            self.assertFalse(result["passes_99_5_percent"])
            self.assertLess(result["overall_accuracy"], 1.0)


if __name__ == "__main__":
    unittest.main()
