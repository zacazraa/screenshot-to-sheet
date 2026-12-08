import asyncio
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock

from slipbot.database import Database
from slipbot.duplicates import today_in
from slipbot.media import Frame
from slipbot.models import SheetWager, TargetField, WagerGrade
from slipbot.service import (
    LIVE_EV_TARGET,
    MINUS_EV_TARGET,
    DeliveryDelayed,
    Submission,
    SubmissionRejected,
    WagerService,
    _target_ev,
    apply_books,
    apply_fair_odds,
    date_live_bets,
    fair_odds_for_live,
    fair_odds_for_minus,
)
from slipbot.sheets import TransientSheetError, WriteResult


def wager(selection="ml orioles", stake="2000", odds=125, **extra):
    return SheetWager(event_date=extra.pop("event_date", "10/17/26"), book=None,
                      selection=selection, stake=Decimal(stake), odds=odds, **extra)


def write_all(wagers, on_plan=None):
    rows = list(range(10, 10 + len(wagers)))
    if on_plan:
        on_plan(rows, wagers)
    return WriteResult(rows=rows, written=list(wagers))


class _Harness:
    """A real database with fake media, parser and sheet writer."""

    def __init__(self, root: Path, parsed: list[SheetWager], writer=None):
        self.root = root
        self.image = root / "upload.jpg"
        self.image.write_bytes(b"screenshot")
        self.database = Database(root / "test.sqlite3")
        self.outcomes = []
        self.parser = SimpleNamespace(parse=AsyncMock(return_value=(parsed, 0, [])),
                                      cache_version="v1")
        self.writer = writer or SimpleNamespace(
            write_many=AsyncMock(side_effect=write_all), recover_many=AsyncMock(),
        )
        media = SimpleNamespace(
            prepare_images=lambda paths: [Frame(path, f"hash-{path.name}", 1.0)
                                          for path in paths],
            work_dir=root / "frames",
        )

        async def callback(_user_id, outcome, error):
            self.outcomes.append((outcome, error))

        self.service = WagerService(
            database=self.database, media=media, parser=self.parser, sheets=self.writer,
            retention_days=7, callback=callback,
        )

    async def run(self, *submissions):
        worker = asyncio.create_task(self.service._run())
        for submission in submissions:
            await self.service.submit(submission)
        await self.service.queue.join()
        for _ in range(20):
            await asyncio.sleep(0)
        worker.cancel()
        with self._suppress():
            await worker

    @staticmethod
    def _suppress():
        import contextlib

        return contextlib.suppress(asyncio.CancelledError)


class SubmissionAdmissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_maintenance_failure_is_reported_without_killing_service_health(self):
        database = SimpleNamespace(
            cleanup=unittest.mock.Mock(side_effect=OSError("temporary disk error")),
            recoverable_batches=lambda: [],
        )
        service = WagerService(
            database=database,
            media=SimpleNamespace(work_dir=Path("/nonexistent/frames")),
            parser=SimpleNamespace(),
            sheets=SimpleNamespace(),
            retention_days=7,
            callback=AsyncMock(),
        )
        service.start()
        await asyncio.sleep(0)
        self.assertTrue(service.healthy)
        await service.stop()

    async def test_full_queue_rejects_before_recording_batch(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [])
            harness.service.queue = asyncio.Queue(maxsize=1)
            await harness.service.queue.put(Submission("S-EXISTING", 10, [harness.image]))
            with self.assertRaisesRegex(SubmissionRejected, "queue is full"):
                await harness.service.submit(Submission("S-NEW", 10, [harness.image]))
            self.assertIsNone(harness.database.get_batch("S-NEW"))
            harness.database.close()

    async def test_any_account_can_upload_without_setup(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager()])
            await harness.run(Submission("S-1", 987654, [harness.image]))
            batch = harness.database.get_batch("S-1")
            self.assertEqual(batch["status"], "complete")
            self.assertEqual(batch["target_sheet"], "zac")
            harness.database.close()


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_settled_wager_is_written_with_its_grade_in_a_single_pass(self):
        with TemporaryDirectory() as directory:
            settled = wager(grade=WagerGrade.WON)
            harness = _Harness(Path(directory), [settled])
            await harness.run(Submission("S-1", 10, [harness.image]))
            self.assertEqual(harness.writer.write_many.await_args.args[0], [settled])
            outcome, error = harness.outcomes[0]
            self.assertIsNone(error)
            self.assertEqual(outcome.wagers_added, 1)
            self.assertEqual(outcome.wagers_graded, 1)
            self.assertIn("Added 1 bet to Zac Wagers (row 10)", outcome.receipt())
            harness.database.close()

    async def test_sheet_duplicates_are_skipped_and_named_in_the_receipt(self):
        with TemporaryDirectory() as directory:
            new, existing = wager("ml orioles"), wager("ml kansas", odds=-110)

            async def write(wagers, on_plan=None):
                on_plan([10], [new])
                return WriteResult(rows=[10], written=[new], duplicates=[(existing, 2291)])

            writer = SimpleNamespace(write_many=AsyncMock(side_effect=write))
            harness = _Harness(Path(directory), [new, existing], writer)
            await harness.run(Submission("S-1", 10, [harness.image]))
            outcome, _error = harness.outcomes[0]
            receipt = outcome.receipt()
            self.assertIn("1 duplicate skipped:", receipt)
            self.assertIn("ml kansas · $2,000 · -110 → already in row 2291", receipt)
            batch = harness.database.get_batch("S-1")
            self.assertEqual(batch["added"], 1)
            self.assertEqual(len(batch["duplicates"]), 1)
            harness.database.close()

    async def test_same_bet_twice_in_one_upload_is_written_once(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager(), wager(), wager("ml texas")])
            await harness.run(Submission("S-1", 10, [harness.image]))
            written = harness.writer.write_many.await_args.args[0]
            self.assertEqual([item.selection for item in written], ["ml orioles", "ml texas"])
            outcome, _error = harness.outcomes[0]
            self.assertIn("repeated in this upload", outcome.receipt())
            harness.database.close()

    async def test_all_duplicates_complete_without_rows(self):
        with TemporaryDirectory() as directory:
            existing = wager()
            writer = SimpleNamespace(write_many=AsyncMock(
                return_value=WriteResult(duplicates=[(existing, 40)])))
            harness = _Harness(Path(directory), [existing], writer)
            await harness.run(Submission("S-1", 10, [harness.image]))
            outcome, _error = harness.outcomes[0]
            self.assertEqual(outcome.wagers_added, 0)
            self.assertIn("No new bets added", outcome.receipt())
            self.assertEqual(harness.database.get_batch("S-1")["status"], "complete")
            harness.database.close()

    async def test_exact_resend_reuses_saved_parse_and_lets_the_sheet_decide(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager()])
            await harness.run(Submission("S-1", 10, [harness.image]))
            await harness.run(Submission("S-2", 10, [harness.image]))
            self.assertEqual(harness.parser.parse.await_count, 1)
            self.assertEqual(harness.writer.write_many.await_count, 2)
            self.assertEqual(harness.database.get_batch("S-2")["status"], "complete")
            harness.database.close()

    async def test_unknown_sheet_write_outcome_verifies_plan_without_writing_again(self):
        with TemporaryDirectory() as directory:
            planned = wager()

            async def lose_write_response(wagers, on_plan):
                on_plan([2], wagers)
                raise TransientSheetError("The read operation timed out")

            writer = SimpleNamespace(write_many=AsyncMock(side_effect=lose_write_response),
                                     recover_many=AsyncMock())
            harness = _Harness(Path(directory), [planned], writer)
            harness.service.SHEET_RETRY_DELAYS_SECONDS = (0,)
            await harness.run(Submission("S-1", 10, [harness.image]))
            for _ in range(20):
                if harness.database.get_batch("S-1")["status"] == "complete":
                    break
                await asyncio.sleep(0)
            self.assertEqual(harness.database.get_batch("S-1")["status"], "complete")
            self.assertEqual(harness.parser.parse.await_count, 1)
            self.assertEqual(writer.write_many.await_count, 1)
            writer.recover_many.assert_awaited_once_with([2], [planned])
            harness.database.close()

    async def test_transient_failure_before_planning_retries_without_second_ai_call(self):
        with TemporaryDirectory() as directory:
            writer = SimpleNamespace(write_many=AsyncMock(side_effect=[
                TransientSheetError("Broken pipe"), WriteResult(rows=[2], written=[wager()]),
            ]))
            harness = _Harness(Path(directory), [wager()], writer)
            harness.service.SHEET_RETRY_DELAYS_SECONDS = (0,)
            await harness.run(Submission("S-1", 10, [harness.image]))
            for _ in range(20):
                if harness.database.get_batch("S-1")["status"] == "complete":
                    break
                await asyncio.sleep(0)
            self.assertEqual(harness.database.get_batch("S-1")["status"], "complete")
            self.assertEqual(harness.parser.parse.await_count, 1)
            self.assertEqual(writer.write_many.await_count, 2)
            harness.database.close()

    async def test_unexpected_error_after_planning_is_retried_not_reported_lost(self):
        with TemporaryDirectory() as directory:
            planned = wager()

            async def crash_after_plan(wagers, on_plan):
                on_plan([2], wagers)
                raise RuntimeError("socket closed unexpectedly")

            writer = SimpleNamespace(write_many=AsyncMock(side_effect=crash_after_plan),
                                     recover_many=AsyncMock())
            harness = _Harness(Path(directory), [planned], writer)
            harness.service.SHEET_RETRY_DELAYS_SECONDS = (0,)
            await harness.run(Submission("S-1", 10, [harness.image]))
            for _ in range(20):
                if harness.database.get_batch("S-1")["status"] == "complete":
                    break
                await asyncio.sleep(0)
            self.assertEqual(harness.database.get_batch("S-1")["status"], "complete")
            writer.recover_many.assert_awaited_once_with([2], [planned])
            self.assertTrue(all(error is None for _outcome, error in harness.outcomes))
            harness.database.close()

    async def test_retries_that_run_out_say_the_write_is_still_pending(self):
        with TemporaryDirectory() as directory:
            async def crash_after_plan(wagers, on_plan):
                on_plan([2], wagers)
                raise TransientSheetError("timed out")

            writer = SimpleNamespace(write_many=AsyncMock(side_effect=crash_after_plan),
                                     recover_many=AsyncMock(side_effect=TransientSheetError("x")))
            harness = _Harness(Path(directory), [wager()], writer)
            harness.service.SHEET_RETRY_DELAYS_SECONDS = (0,)
            await harness.run(Submission("S-1", 10, [harness.image]))
            for _ in range(20):
                if harness.database.get_batch("S-1")["status"] == "unknown_write_outcome":
                    break
                await asyncio.sleep(0)
            for _ in range(20):
                await asyncio.sleep(0)
            self.assertEqual(harness.database.get_batch("S-1")["status"], "unknown_write_outcome")
            [(_outcome, error)] = harness.outcomes
            self.assertIsInstance(error, DeliveryDelayed)
            self.assertIn("row 2", str(error))
            self.assertIn("keeps retrying", str(error))

            # Maintenance keeps retrying without a restart, quietly.
            writer.recover_many.side_effect = None
            harness.service.UNCONFIRMED_RETRY_SECONDS = 0
            await harness.service._retry_unconfirmed()
            for _ in range(40):
                if harness.database.get_batch("S-1")["status"] == "complete":
                    break
                await asyncio.sleep(0)
            self.assertEqual(harness.database.get_batch("S-1")["status"], "complete")
            harness.database.close()

    async def test_a_sheet_that_needs_fixing_fails_clearly_instead_of_retrying(self):
        from slipbot.sheets import NoSafeRows

        with TemporaryDirectory() as directory:
            writer = SimpleNamespace(
                write_many=AsyncMock(side_effect=NoSafeRows("Zac Wagers needs 1 empty row")),
                recover_many=AsyncMock())
            harness = _Harness(Path(directory), [wager()], writer)
            await harness.run(Submission("S-1", 10, [harness.image]))
            self.assertEqual(harness.database.get_batch("S-1")["status"], "failed")
            [(_outcome, error)] = harness.outcomes
            self.assertIsInstance(error, NoSafeRows)
            self.assertEqual(writer.write_many.await_count, 1)
            harness.database.close()

    async def test_budget_hold_is_reported_once(self):
        from slipbot.budget import BudgetExceeded

        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager()])
            harness.parser.parse.side_effect = BudgetExceeded("Monthly AI budget would be exceeded")
            await harness.run(Submission("S-1", 10, [harness.image]))
            # Maintenance requeues held batches; the next attempt is held again.
            worker = asyncio.create_task(harness.service._run())
            harness.database.update_batch("S-1", status="queued")
            await harness.service._enqueue(Submission("S-1", 10, [harness.image]))
            await harness.service.queue.join()
            worker.cancel()
            with harness._suppress():
                await worker
            self.assertEqual(harness.database.get_batch("S-1")["status"], "budget_hold")
            self.assertEqual(harness.parser.parse.await_count, 2)
            self.assertEqual(len(harness.outcomes), 1)
            harness.database.close()

    async def test_receipt_failure_cannot_crash_processing_worker(self):
        async def broken_callback(_user_id, _outcome, _error):
            raise RuntimeError("Telegram unavailable")

        service = object.__new__(WagerService)
        service.callback = broken_callback
        await service._notify(123, None, RuntimeError("parse failed"))


class EvModeTests(unittest.IsolatedAsyncioTestCase):
    async def _fair_odds_written(self, harness, *submissions):
        await harness.run(*submissions)
        return [[item.fair_odds for item in call.args[0]]
                for call in harness.writer.write_many.await_args_list]

    async def test_no_command_is_a_normal_bet_without_fair_odds(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager(odds=-110)])
            self.assertEqual(await self._fair_odds_written(
                harness, Submission("S-1", 10, [harness.image])), [[None]])
            harness.database.close()

    async def test_pending_live_applies_to_the_next_upload_only(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager(odds=-110)])
            harness.database.set_pending_live_ev(10)
            second = harness.root / "second.jpg"
            second.write_bytes(b"another screenshot")
            self.assertEqual(await self._fair_odds_written(
                harness, Submission("S-1", 10, [harness.image]),
                Submission("S-2", 10, [second])), [[-118], [None]])
            harness.database.close()

    async def test_live_upload_writes_todays_date(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager(event_date=None, odds=330)])
            harness.service.timezone = "America/New_York"
            await harness.run(Submission("S-1", 10, [harness.image], live_ev=True))
            [written] = harness.writer.write_many.await_args.args[0]
            self.assertEqual(written.event_date, f"{today_in('America/New_York'):%-m/%-d/%y}")
            self.assertEqual(written.fair_odds, 315)
            harness.database.close()

    async def test_live_date_is_the_upload_day_not_the_processing_day(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager(event_date=None, odds=330)])
            harness.service.timezone = "America/New_York"
            # 11:58 pm Eastern on 10/16, processed after midnight.
            batch = {"created_at": "2026-10-17T03:58:00+00:00"}
            self.assertEqual(harness.service._upload_date(batch), date(2026, 10, 16))
            self.assertEqual(harness.service._upload_date({}),
                             today_in("America/New_York"))
            harness.database.close()

    async def test_caption_minus_replaces_a_pending_live_mode(self):
        with TemporaryDirectory() as directory:
            harness = _Harness(Path(directory), [wager(odds=-110)])
            harness.database.set_pending_live_ev(10)
            self.assertEqual(await self._fair_odds_written(
                harness, Submission("S-1", 10, [harness.image], minus=True)), [[103]])
            self.assertFalse(harness.database.get_pending_live_ev(10))
            harness.database.close()


class LiveDateTests(unittest.TestCase):
    def test_live_bets_are_dated_today_and_lose_the_missing_date_note(self):
        undated = SheetWager(event_date=None, book=None, selection="ml duke",
                             stake=Decimal("227"), odds=330,
                             notes={"event_date": "date not visible", "book": "x"},
                             uncertain_fields={TargetField.DATE, TargetField.BOOK})
        [dated] = date_live_bets([undated], date(2026, 10, 17))
        self.assertEqual(dated.event_date, "10/17/26")
        self.assertEqual(dated.notes, {"book": "x"})
        self.assertEqual(dated.uncertain_fields, {TargetField.BOOK})


class FairOddsTests(unittest.TestCase):
    def test_live_targets_plus_three_and_a_half_percent(self):
        self.assertEqual(LIVE_EV_TARGET, Decimal("0.035"))
        self.assertEqual(fair_odds_for_live(-110), -118)
        self.assertEqual(fair_odds_for_live(150), 142)
        self.assertEqual(fair_odds_for_live(-200), -223)

    def test_minus_targets_minus_six_percent(self):
        self.assertEqual(MINUS_EV_TARGET, Decimal("-0.06"))
        self.assertEqual(fair_odds_for_minus(-110), 103)
        self.assertEqual(fair_odds_for_minus(150), 166)
        self.assertEqual(fair_odds_for_minus(-200), -168)

    def test_chosen_integer_is_closest_to_the_target(self):
        for target, calculate in ((LIVE_EV_TARGET, fair_odds_for_live),
                                  (MINUS_EV_TARGET, fair_odds_for_minus)):
            for offered in (-500, -200, -110, -101, 100, 101, 150, 500):
                with self.subTest(target=target, offered=offered):
                    chosen = calculate(offered)
                    error = abs(_target_ev(offered, chosen) - target)
                    for neighbour in (chosen - 1, chosen + 1):
                        if neighbour <= -100 or neighbour >= 100:
                            self.assertLessEqual(
                                error, abs(_target_ev(offered, neighbour) - target))

    def test_unreachable_live_target_leaves_fair_blank_instead_of_failing(self):
        for offered in (-2500, -3000, -10000):
            with self.subTest(offered=offered):
                self.assertIsNone(fair_odds_for_live(offered))
        self.assertIsNotNone(fair_odds_for_minus(-3000))

    def test_missing_odds_keep_fair_blank(self):
        result = apply_fair_odds([wager(odds=None)], live=True, minus=False)
        self.assertIsNone(result[0].fair_odds)

    def test_minus_wins_if_both_flags_are_set(self):
        result = apply_fair_odds([wager(odds=-110)], live=True, minus=True)
        self.assertEqual(result[0].fair_odds, 103)


if __name__ == "__main__":
    unittest.main()


class BookTests(unittest.TestCase):
    ACCOUNTS = frozenset({"ABC-DK", "ABC-CZR", "EX - KAL"})

    def test_prefix_and_identified_book_fill_the_account(self):
        [written] = apply_books([wager(source_book_code="DK", book_name="DraftKings (DK)",
                                       uncertain_fields={TargetField.BOOK})],
                                "ABC", self.ACCOUNTS)
        self.assertEqual(written.book, "ABC-DK")
        self.assertNotIn(TargetField.BOOK, written.uncertain_fields)

    def test_exchange_accounts_need_no_prefix(self):
        [written] = apply_books([wager(source_book_code="KALSHI")], None, self.ACCOUNTS)
        self.assertEqual(written.book, "EX - KAL")

    def test_no_prefix_leaves_a_sportsbook_blank(self):
        [written] = apply_books([wager(source_book_code="DK")], None, self.ACCOUNTS)
        self.assertIsNone(written.book)

    def test_an_account_that_does_not_exist_is_not_written(self):
        [written] = apply_books([wager(source_book_code="BET365")], "ABC", self.ACCOUNTS)
        self.assertIsNone(written.book)
        self.assertIn("ABC-BET is not in the account list", written.notes["book"])

    def test_unreadable_account_list_still_writes_the_book(self):
        [written] = apply_books([wager(source_book_code="CZR")], "ABC", None)
        self.assertEqual(written.book, "ABC-CZR")
