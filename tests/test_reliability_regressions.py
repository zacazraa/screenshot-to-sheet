"""Offline regression tests for parser reliability and delivery recovery.

Run from the repository: .venv/bin/python analysis/parser_failure_probes.py
The reviewed revision is expected to fail these checks. No credentials or network used.
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from test_sheets import _FakeService  # noqa: E402

from slipbot.accuracy import GoldenBatch, GoldenWager, evaluate_accuracy  # noqa: E402
from slipbot.budget import BudgetManager  # noqa: E402
from slipbot.database import Database  # noqa: E402
from slipbot.models import ParsedBatch, ParsedWager, SheetWager  # noqa: E402
from slipbot.parser import BetslipParser  # noqa: E402
from slipbot.reconciliation import (  # noqa: E402
    AcceptedWagerDecision,
    ObservationSource,
    ReconciliationEvidence,
    ReconciliationResult,
    WagerObservation,
    WagerReconciler,
)
from slipbot.service import Submission, WagerService  # noqa: E402
from slipbot.sheets import GoogleSheetsWriter, SheetConflict  # noqa: E402

BASE = dict(selection="1.5 yankees", stake=100, odds=110, bet_id="12345678901234567")


def reconcile(wagers):
    return WagerReconciler().reconcile(
        ReconciliationEvidence(
            observations=tuple(
                WagerObservation(
                    observation_id=f"observation-{i}",
                    source=ObservationSource(
                        source_id=f"source-{i}", kind="screenshot", ordinal=i,
                        frame_start=0, frame_end=11,
                    ),
                    wager=wager,
                )
                for i, wager in enumerate(wagers)
            )
        )
    )


class ParserFailureProbes(unittest.IsolatedAsyncioTestCase):
    def test_opposite_spreads_are_flagged_never_silently_merged(self):
        result = reconcile([
            ParsedWager(**BASE),
            ParsedWager(**{**BASE, "selection": "-1.5 yankees"}),
        ])
        self.assertEqual(len(result.accepted), 1)
        self.assertIn("readings disagreed", result.accepted[0].notes["selection"],
                      "opposite signs were accepted as an expansion without review")

    def test_grade_conflict_must_remain_unresolved(self):
        result = reconcile([ParsedWager(**BASE, grade=g) for g in ("Y", "N", "Y")])
        self.assertIsNone(result.accepted[0].wager.grade, "third view erased the grade conflict")

    async def test_uncertain_selection_is_written_with_a_review_note(self):
        parser = BetslipParser(
            object(), object(), "fixture", "fixture", ROOT / "config/parser-contract.md"
        )
        parser._request = AsyncMock(return_value=ParsedBatch(
            wagers=[ParsedWager(**BASE, uncertain_fields=["selection"])], visible_card_count=1
        ))
        wagers, warnings, _ = await parser._parse_chunks("PROBE", [Path("mock.jpg")])
        self.assertEqual(len(wagers), 1, "an uncertain bet must be written, not dropped")
        self.assertEqual(wagers[0].notes["selection"], "selection unclear; check")
        self.assertEqual(warnings, 0)

    def test_distinct_opaque_ids_must_not_merge_without_identity_evidence(self):
        result = reconcile([
            ParsedWager(**{**BASE, "bet_id": bid, "book_code": "FD"})
            for bid in ("FD-100", "FD-200")
        ])
        self.assertEqual(len(result.accepted), 2, "unsupported ID formats were treated as no ID")

    def test_accuracy_gate_must_not_credit_one_output_twice(self):
        fields = dict(selection="ml yankees", stake=100, odds=110)
        golden = GoldenBatch(visible_card_count=2, wagers=(
            GoldenWager(**fields, bet_id="12345678901234567"),
            GoldenWager(**fields, bet_id="12345678901234568"),
        ))
        actual = ReconciliationResult(
            accepted=(AcceptedWagerDecision(
                wager=ParsedWager(**fields, bet_id="12345678901234568"),
                observation_ids=("one",),
            ),),
        )
        self.assertFalse(evaluate_accuracy(golden, actual).passes_release_gates)

    async def test_recovery_must_not_overwrite_another_wager(self):
        with TemporaryDirectory() as directory:
            database = Database(Path(directory) / "probe.sqlite3")
            try:
                old = SheetWager(
                    event_date="9/6/26", book=None, selection="ml yankees",
                    stake=100, odds=110,
                )
                newer = old.model_copy(update={"selection": "ml mets"})
                api = _FakeService()
                writer = GoogleSheetsWriter(api, "mock", "Sam Wagers")
                await writer._locked_call(writer._replace_many_sync, [3], [newer])
                database.create_batch("OLD", 1, "old", [], False)
                database.update_batch(
                    "OLD", status="writing", rows=[3], payload=[old.model_dump(mode="json")]
                )
                service = WagerService(
                    database, SimpleNamespace(), SimpleNamespace(), writer, 7, AsyncMock()
                )
                with self.assertRaises(SheetConflict):
                    await service._resume_sheet_delivery(Submission("OLD", 1, []))
                self.assertEqual(api.api.cells[(3, 3)], newer.selection)
            finally:
                database.close()

    async def test_pre_request_failure_must_release_budget_reservation(self):
        with TemporaryDirectory() as directory:
            database = Database(Path(directory) / "probe.sqlite3")
            try:
                parser = BetslipParser(
                    object(), BudgetManager(database, 500), "gpt-5.6-luna", "gpt-5.6-luna",
                    ROOT / "config/parser-contract.md",
                )
                with self.assertRaises(FileNotFoundError):
                    await parser._request("MISSING", "gpt-5.6-luna", [Path(directory) / "absent"])
                self.assertEqual(database.stale_ai_reservation_count(0), 0)
            finally:
                database.close()

    async def test_cancellation_must_release_or_reconcile_budget_reservation(self):
        with TemporaryDirectory() as directory:
            database = Database(Path(directory) / "probe.sqlite3")
            try:
                image = Path(directory) / "fixture.jpg"
                image.write_bytes(b"not decoded by the mocked request")
                started = asyncio.Event()

                async def suspended_request(**kwargs):
                    started.set()
                    await asyncio.Event().wait()

                client = SimpleNamespace(responses=SimpleNamespace(parse=suspended_request))
                parser = BetslipParser(
                    client, BudgetManager(database, 500), "gpt-5.6-luna", "gpt-5.6-luna",
                    ROOT / "config/parser-contract.md",
                )
                task = asyncio.create_task(parser._request("CANCEL", "gpt-5.6-luna", [image]))
                await started.wait()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertEqual(database.stale_ai_reservation_count(0), 0)
            finally:
                database.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
