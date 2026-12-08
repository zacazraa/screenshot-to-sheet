from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from itertools import zip_longest
from pathlib import Path

FIELDS = ("event_date", "book", "selection", "stake", "odds")


def score(expected_file: Path, actual_file: Path) -> dict:
    with expected_file.open(newline="", encoding="utf-8") as handle:
        expected = list(csv.DictReader(handle))
    actual = json.loads(actual_file.read_text(encoding="utf-8"))
    actual_rows = actual["wagers"] if isinstance(actual, dict) else actual
    total = Counter()
    correct = Counter()
    for expected_row, actual_row in zip_longest(expected, actual_rows):
        for field in FIELDS:
            total[field] += 1
            if (
                expected_row is not None
                and actual_row is not None
                and str(expected_row.get(field, "")).strip()
                == str(actual_row.get(field, "")).strip()
            ):
                correct[field] += 1
    per_field = {
        field: (correct[field] / total[field] if total[field] else 0.0) for field in FIELDS
    }
    denominator = sum(total.values())
    return {
        "expected_rows": len(expected),
        "actual_rows": len(actual_rows),
        "field_accuracy": per_field,
        "overall_accuracy": sum(correct.values()) / denominator if denominator else 0.0,
        "passes_99_5_percent": denominator > 0 and sum(correct.values()) / denominator >= 0.995,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Score a structured parser result against labeled wagers."
    )
    parser.add_argument("expected_csv", type=Path)
    parser.add_argument("actual_json", type=Path)
    args = parser.parse_args()
    print(json.dumps(score(args.expected_csv, args.actual_json), indent=2))


if __name__ == "__main__":
    main()
