from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from .book_codes import resolve_book
from .budget import BudgetExceeded
from .database import Database
from .duplicates import collapse_batch_duplicates, today_in
from .media import MediaProcessor, sha256_file
from .models import (
    UNREAD_MARKER,
    BatchOutcome,
    SheetWager,
    TargetField,
    describe_wager,
    format_row_list,
)
from .parser import BetslipParser
from .sheets import (
    GoogleSheetsWriter,
    SheetConflict,
    SheetSetupError,
    TransientSheetError,
    WriteResult,
)

LOGGER = logging.getLogger(__name__)

TARGET_SHEET = "zac"
LIVE_EV_TARGET = Decimal("0.035")
MINUS_EV_TARGET = Decimal("-0.06")
PARSE_CACHE_SETTINGS = "zac-wagers-v1"


class DeliveryDelayed(RuntimeError):
    """The sheet write is still pending; the bot keeps retrying on its own."""


@dataclass(frozen=True)
class Submission:
    batch_id: str
    telegram_user_id: int
    media_paths: list[Path]
    minus: bool = False
    live_ev: bool = False
    # The chat the upload came from (a group, or the sender's DM).
    chat_id: int | None = None
    # Account prefix typed with the upload ("/minus abc"): Book becomes ABC-DK.
    book_prefix: str | None = None

    @property
    def reply_to(self) -> int:
        return self.chat_id or self.telegram_user_id

    @classmethod
    def from_batch(cls, batch: dict) -> Submission:
        return cls(batch["batch_id"], batch["telegram_user_id"],
                   [Path(p) for p in batch["media_paths"]], chat_id=batch.get("chat_id"))


class SubmissionRejected(RuntimeError):
    """The bot is healthy but cannot safely admit this submission."""


OutcomeCallback = Callable[[int, BatchOutcome | None, Exception | None], Awaitable[None]]
ProgressCallback = Callable[[int, str, str], Awaitable[None]]


def _american_to_decimal(odds: int) -> Decimal:
    value = Decimal(odds)
    if odds > 0:
        return Decimal(1) + value / Decimal(100)
    return Decimal(1) + Decimal(100) / abs(value)


def _target_ev(offered_odds: int, fair_odds: int) -> Decimal:
    return _american_to_decimal(offered_odds) / _american_to_decimal(fair_odds) - 1


def fair_odds_for_target_ev(offered_odds: int, target_ev: Decimal) -> int | None:
    """Return integer American fair odds closest to the requested EV.

    None when the target is unreachable: a heavy favorite cannot be +3.5% EV
    because the fair price would have to be shorter than -10000.
    """
    if offered_odds == 0 or -100 < offered_odds < 100:
        return None
    offered_decimal = _american_to_decimal(offered_odds)
    fair_decimal = offered_decimal / (1 + target_ev)
    if fair_decimal <= Decimal("1.01"):
        return None
    raw = (fair_decimal - 1) * 100 if fair_decimal >= 2 else -100 / (fair_decimal - 1)
    floor = int(raw.to_integral_value(rounding=ROUND_FLOOR))
    candidates = {value for value in range(floor - 3, floor + 5) if value <= -100 or value >= 100}
    candidates.update({-100, 100})
    return min(
        candidates,
        key=lambda value: (
            abs(_target_ev(offered_odds, value) - target_ev),
            abs(Decimal(value) - raw),
            value,
        ),
    )


def fair_odds_for_live(offered_odds: int) -> int | None:
    return fair_odds_for_target_ev(offered_odds, LIVE_EV_TARGET)


def fair_odds_for_minus(offered_odds: int) -> int | None:
    return fair_odds_for_target_ev(offered_odds, MINUS_EV_TARGET)


def date_live_bets(wagers: list[SheetWager], today: date) -> list[SheetWager]:
    """Live bets are placed on games in progress: date them today.

    In-play betslips show a game clock rather than a date, so without this the
    Date cell would be blank.
    """
    stamp = f"{today.month}/{today.day}/{today:%y}"
    result = []
    for wager in wagers:
        notes = {key: value for key, value in wager.notes.items()
                 if key != TargetField.DATE.value}
        result.append(wager.model_copy(update={
            "event_date": stamp,
            "notes": notes,
            "uncertain_fields": wager.uncertain_fields - {TargetField.DATE},
        }))
    return result


def apply_books(wagers: list[SheetWager], prefix: str | None,
                accounts: frozenset[str] | None) -> list[SheetWager]:
    """Fill Book from the sportsbook the parser saw and the upload's account prefix.

    A book that is not one of the sheet's accounts (ABC-BET when ABC has no
    bet365) is a misread sportsbook or a wrong prefix: Book stays blank with a
    note instead of writing an account the balances would never match.
    """
    result = []
    for wager in wagers:
        book = resolve_book(prefix, wager.source_book_code)
        if book is None:
            result.append(wager)
            continue
        if accounts is not None and book not in accounts:
            notes = {**wager.notes, TargetField.BOOK.value: (
                f"{book} is not in the account list; check the book")}
            result.append(wager.model_copy(update={"notes": notes}))
            continue
        result.append(wager.model_copy(update={
            "book": book,
            "uncertain_fields": set(wager.uncertain_fields) - {TargetField.BOOK},
        }))
    return result


def apply_fair_odds(wagers: list[SheetWager], *, live: bool, minus: bool) -> list[SheetWager]:
    if not live and not minus:
        return wagers
    calculate = fair_odds_for_minus if minus else fair_odds_for_live
    result = []
    for wager in wagers:
        fair = calculate(wager.odds) if wager.odds is not None else None
        result.append(wager.model_copy(update={"fair_odds": fair}))
    return result


class WagerService:
    SHEET_RETRY_DELAYS_SECONDS = (30, 120, 600)
    # Unknown-outcome writes are retried again after this long without a restart.
    UNCONFIRMED_RETRY_SECONDS = 900

    def __init__(
        self,
        database: Database,
        media: MediaProcessor,
        parser: BetslipParser,
        sheets: GoogleSheetsWriter,
        retention_days: int,
        callback: OutcomeCallback,
        progress_callback: ProgressCallback | None = None,
        max_queue_size: int = 20,
        max_queued_batches_per_user: int = 3,
        parser_workers: int = 2,
        timezone: str = "America/New_York",
    ) -> None:
        self.database = database
        self.media = media
        self.parser = parser
        self.sheets = sheets
        self.retention_days = retention_days
        self.timezone = timezone
        self.callback = callback
        self.progress_callback = progress_callback
        self.queue: asyncio.Queue[Submission] = asyncio.Queue(maxsize=max_queue_size)
        self.max_queued_batches_per_user = max_queued_batches_per_user
        if parser_workers < 1:
            raise ValueError("parser_workers must be positive")
        if isinstance(sheets, GoogleSheetsWriter):
            sheets.reserved_rows = lambda: database.reserved_rows(TARGET_SHEET)
            sheets.planned_wagers = lambda: [
                (row, SheetWager.model_validate(payload))
                for row, payload in database.planned_wagers(TARGET_SHEET)
            ]
            sheets.today = lambda: today_in(timezone)
        self._worker: asyncio.Task | None = None
        self._maintenance: asyncio.Task | None = None
        self._recovery: asyncio.Task | None = None
        self._sheet_retry_tasks: set[asyncio.Task] = set()
        self._budget_notified: set[str] = set()
        self._paused = False
        self._parse_slots = asyncio.Semaphore(parser_workers)
        self._parse_tasks: dict[str, asyncio.Task] = {}
        self._admitted: set[str] = set()
        self.maintenance_callback = None
        self._delivery_locks: dict[str, asyncio.Lock] = {}
        self._submission_lock = asyncio.Lock()

    @staticmethod
    def new_batch_id() -> str:
        return f"S-{uuid.uuid4().hex[:8].upper()}"

    def start(self) -> None:
        if not self._worker or self._worker.done():
            self._worker = asyncio.create_task(self._run(), name="sheet-writer")
            self._maintenance = asyncio.create_task(
                self._maintenance_loop(), name="retention-cleanup"
            )
            self._recovery = asyncio.create_task(self._recover(), name="batch-recovery")
            self._recovery.add_done_callback(self._log_background_failure)

    @staticmethod
    def _log_background_failure(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        if error := task.exception():
            LOGGER.error(
                "Background task %s failed",
                task.get_name(),
                exc_info=(type(error), error, error.__traceback__),
            )

    async def stop(self) -> None:
        for task in self._parse_tasks.values():
            task.cancel()
        if self._parse_tasks:
            await asyncio.gather(*self._parse_tasks.values(), return_exceptions=True)
        self._parse_tasks.clear()
        for task in (self._worker, self._maintenance, self._recovery):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        for task in self._sheet_retry_tasks:
            task.cancel()
        if self._sheet_retry_tasks:
            await asyncio.gather(*self._sheet_retry_tasks, return_exceptions=True)

    async def submit(self, submission: Submission) -> bool:
        async with self._submission_lock:
            return await self._submit_locked(submission)

    async def _submit_locked(self, submission: Submission) -> bool:
        if self.queue.full():
            raise SubmissionRejected("Processing queue is full; please retry later.")
        if (
            self.database.active_batch_count(submission.telegram_user_id)
            >= self.max_queued_batches_per_user
        ):
            raise SubmissionRejected(
                "This account already has the maximum number of active batches."
            )
        # Telegram can deliver the same attachment twice in one media group.
        # The media key also lets an exact re-send reuse its saved parse.
        media_hashes = await asyncio.to_thread(
            lambda: list(dict.fromkeys(sha256_file(path) for path in submission.media_paths))
        )
        if not self.database.create_batch(
            submission.batch_id,
            submission.telegram_user_id,
            "|".join(media_hashes),
            submission.media_paths,
            False,
            minus=submission.minus,
            live_ev=submission.live_ev,
            target_sheet=TARGET_SHEET,
            chat_id=submission.chat_id,
            book_prefix=submission.book_prefix,
        ):
            return False
        if submission.minus or submission.live_ev or submission.book_prefix:
            # An upload-caption mode replaces any queued mode or prefix; they
            # apply to one upload only, so nothing may leak to the next.
            self.database.clear_pending_ev(submission.telegram_user_id)
        else:
            self.database.assign_pending_minus_to_batch(
                submission.telegram_user_id, submission.batch_id
            )
            self.database.assign_pending_live_ev_to_batch(
                submission.telegram_user_id, submission.batch_id
            )
            self.database.assign_pending_book_to_batch(
                submission.telegram_user_id, submission.batch_id
            )
        await self._enqueue(submission)
        return True

    async def _enqueue(self, submission: Submission) -> None:
        if submission.batch_id in self._admitted:
            return
        self._admitted.add(submission.batch_id)
        if self._worker is not None and not self._worker.done():
            self._parse_tasks[submission.batch_id] = asyncio.create_task(
                self._prepare_limited(submission), name=f"parse-{submission.batch_id}"
            )
        await self.queue.put(submission)

    async def _prepare_limited(self, submission: Submission):
        async with self._parse_slots:
            while self._paused:
                await asyncio.sleep(1)
            return await self._prepare(submission)

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def healthy(self) -> bool:
        if not self._worker or self._worker.done():
            return False
        if not self._maintenance or self._maintenance.done():
            return False
        if not self._recovery:
            return False
        return not self._recovery.done() or self._recovery.exception() is None

    async def _notify(
        self, user_id: int, outcome: BatchOutcome | None, error: Exception | None
    ) -> None:
        try:
            await self.callback(user_id, outcome, error)
        except Exception:
            # Receipt delivery must never stop the only processing worker.
            LOGGER.exception("Unable to deliver batch outcome to %s", user_id)

    async def _progress(self, user_id: int, batch_id: str, message: str) -> None:
        if not self.progress_callback:
            return
        try:
            await self.progress_callback(user_id, batch_id, message)
        except Exception:
            LOGGER.exception("Unable to deliver progress for %s", batch_id)

    async def _run(self) -> None:
        while True:
            submission = await self.queue.get()
            try:
                while self._paused:
                    await asyncio.sleep(1)
                await self._process(submission)
            except BudgetExceeded as exc:
                self.database.update_batch(
                    submission.batch_id, status="budget_hold", error=str(exc)[:1000]
                )
                # A held batch is retried every minute; tell the user once.
                if submission.batch_id not in self._budget_notified:
                    self._budget_notified.add(submission.batch_id)
                    await self._notify(submission.reply_to, None, exc)
            except SheetConflict as exc:
                self.database.update_batch(submission.batch_id, status="delivery_conflict",
                                           error=str(exc))
                await self._notify(submission.reply_to, None, exc)
            except TransientSheetError as exc:
                batch = self.database.get_batch(submission.batch_id)
                if batch and batch["status"] in {"delivery", "writing"} and batch["payload"]:
                    self.database.update_batch(
                        submission.batch_id, status=batch["status"], error=str(exc)[:1000],
                    )
                    await self._progress(
                        submission.reply_to,
                        submission.batch_id,
                        "Google Sheets is temporarily unavailable; retrying automatically.\n"
                        f"Batch: {submission.batch_id}",
                    )
                    self._schedule_sheet_retry(submission)
                else:
                    self.database.update_batch(
                        submission.batch_id, status="failed", error=str(exc)[:1000]
                    )
                    await self._notify(submission.reply_to, None, exc)
            except Exception as exc:
                batch = self.database.get_batch(submission.batch_id)
                if batch and batch["status"] == "complete":
                    LOGGER.exception("Post-completion callback failed for %s", submission.batch_id)
                    continue
                if isinstance(exc, SheetSetupError) and not (batch or {}).get("rows"):
                    # The sheet needs a fix first; retrying every 15 minutes
                    # would only hide that behind "couldn't reach Sheets".
                    self.database.update_batch(
                        submission.batch_id, status="failed", error=str(exc)[:1000])
                    await self._notify(submission.reply_to, None, exc)
                    continue
                if batch and batch["status"] in {"delivery", "writing"} and batch["payload"]:
                    # The bets are parsed and saved; only the sheet write is
                    # unfinished. Retrying verifies planned rows before writing,
                    # and sheet duplicate checks make a fresh write safe.
                    LOGGER.exception("Sheet delivery for %s failed; retrying",
                                     submission.batch_id)
                    self.database.update_batch(
                        submission.batch_id, status=batch["status"], error=str(exc)[:1000]
                    )
                    await self._progress(
                        submission.reply_to, submission.batch_id,
                        "Writing to the sheet hit an error; retrying automatically.\n"
                        f"Batch: {submission.batch_id}",
                    )
                    self._schedule_sheet_retry(submission)
                    continue
                LOGGER.exception("Batch %s failed", submission.batch_id)
                self.database.update_batch(
                    submission.batch_id, status="failed", error=str(exc)[:1000]
                )
                await self._notify(submission.reply_to, None, exc)
            finally:
                self._admitted.discard(submission.batch_id)
                self.queue.task_done()

    async def _prepare(self, submission: Submission):
        batch = self.database.get_batch(submission.batch_id)
        if batch and batch["status"] == "parsed" and batch["payload"] is not None:
            return ([SheetWager.model_validate(item) for item in batch["payload"]],
                    batch["rejected"], batch["rejection_reasons"])
        self.database.update_batch(submission.batch_id, status="processing")
        parser_version = getattr(self.parser, "cache_version", None)
        media_key = str(batch.get("media_key") or "") if batch else ""
        cached = (
            self.database.get_video_parse_cache(media_key, parser_version, PARSE_CACHE_SETTINGS)
            if media_key and parser_version
            else None
        )
        if cached:
            wagers = [SheetWager.model_validate(item) for item in cached["wagers"]]
            rejected = int(cached["rejected"])
            rejection_reasons = list(cached["rejection_reasons"])
            self.database.save_parse_audit(submission.batch_id, cached.get("audit", {}))
        else:
            frames = await asyncio.to_thread(self.media.prepare_images, submission.media_paths)
            seen: set[str] = set()
            unique_paths = []
            for frame in frames:
                if frame.fingerprint not in seen:
                    seen.add(frame.fingerprint)
                    unique_paths.append(frame.path)
            if not unique_paths:
                raise ValueError("No readable images were supplied.")
            result = await self.parser.parse(
                submission.batch_id, unique_paths, upload_date=self._upload_date(batch or {}))
            wagers, rejected, rejection_reasons = result
            audit = getattr(result, "audit", {})
            self.database.save_parse_audit(submission.batch_id, audit)
            # A partial read must not be replayed when the same screenshots are resent.
            if media_key and parser_version and not any(
                UNREAD_MARKER in reason for reason in rejection_reasons
            ):
                self.database.put_video_parse_cache(
                    media_key,
                    parser_version,
                    PARSE_CACHE_SETTINGS,
                    [wager.model_dump(mode="json") for wager in wagers],
                    rejected,
                    rejection_reasons,
                    self.retention_days,
                    audit=audit,
                )
        self.database.update_batch(
            submission.batch_id, status="parsed",
            payload=[w.model_dump(mode="json") for w in wagers],
            rejected=rejected, rejection_reasons=rejection_reasons,
        )
        return wagers, rejected, rejection_reasons

    def _upload_date(self, batch: dict) -> date:
        """The local date the upload arrived, even if it is processed after midnight."""
        try:
            created = datetime.fromisoformat(str(batch["created_at"]))
            return created.astimezone(ZoneInfo(self.timezone)).date()
        except (KeyError, TypeError, ValueError):
            return today_in(self.timezone)

    async def _process(self, submission: Submission) -> None:
        task = self._parse_tasks.pop(submission.batch_id, None)
        wagers, rejected, rejection_reasons = (
            await task if task is not None else await self._prepare_limited(submission)
        )
        batch = self.database.get_batch(submission.batch_id) or {}
        if batch.get("live_ev") and not batch.get("minus"):
            wagers = date_live_bets(wagers, self._upload_date(batch))
        wagers, repeats = collapse_batch_duplicates(wagers)
        wagers = apply_fair_odds(
            wagers, live=bool(batch.get("live_ev")), minus=bool(batch.get("minus")),
        )
        wagers = apply_books(wagers, batch.get("book_prefix"), await self._known_accounts())
        duplicates = [f"{describe_wager(wager)} → repeated in this upload" for wager in repeats]
        if not wagers:
            await self._complete(submission, WriteResult(), duplicates,
                                 rejected, rejection_reasons)
            return
        self.database.update_batch(
            submission.batch_id,
            status="delivery",
            payload=[wager.model_dump(mode="json") for wager in wagers],
            flagged=sum(wager.flagged for wager in wagers),
            rejected=rejected,
            rejection_reasons=rejection_reasons,
            duplicates=duplicates,
        )
        result = await self.sheets.write_many(
            wagers, on_plan=self._plan_recorder(submission.batch_id, wagers, duplicates),
        )
        await self._complete(submission, result, duplicates, rejected, rejection_reasons)

    async def _known_accounts(self) -> frozenset[str] | None:
        reader = getattr(self.sheets, "known_accounts", None)
        if reader is None:
            return None
        try:
            return await reader()
        except Exception:
            LOGGER.warning("Account list unavailable; Book is written unchecked", exc_info=True)
            return None

    def _plan_recorder(self, batch_id: str, wagers: list[SheetWager], duplicates: list[str]):
        def record_plan(rows: list[int], written: list[SheetWager]) -> None:
            written_ids = {id(wager) for wager in written}
            skipped = [
                f"{describe_wager(wager)} → already in the sheet"
                for wager in wagers if id(wager) not in written_ids
            ]
            self.database.update_batch(
                batch_id,
                status="writing",
                rows=rows,
                payload=[wager.model_dump(mode="json") for wager in written],
                duplicates=[*duplicates, *skipped],
            )

        return record_plan

    async def _complete(
        self,
        submission: Submission,
        result: WriteResult,
        duplicates: list[str],
        rejected: int,
        rejection_reasons: list[str],
    ) -> None:
        duplicate_lines = [
            *duplicates,
            *(f"{describe_wager(wager)} → already in row {row}"
              for wager, row in result.duplicates),
        ]
        batch = self.database.get_batch(submission.batch_id) or {}
        mode = ("Minus -6% EV" if batch.get("minus")
                else "Live +3.5% EV" if batch.get("live_ev") else None)
        blank_fair = sum(wager.fair_odds is None and wager.odds is not None
                         for wager in result.written)
        if mode and blank_fair:
            # A heavy favourite has no fair price at the target edge.
            mode += f"; Fair blank on {blank_fair}: price too short for the target"
        outcome = BatchOutcome(
            batch_id=submission.batch_id,
            mode=mode,
            rows_written=result.rows,
            wagers_added=len(result.rows),
            flagged_wagers=sum(wager.flagged for wager in result.written),
            wagers_graded=sum(wager.grade is not None for wager in result.written),
            duplicates=duplicate_lines,
            rejected_items=rejected,
            rejection_reasons=rejection_reasons,
        )
        self.database.update_batch(
            submission.batch_id,
            status="complete",
            rows=outcome.rows_written,
            payload=(
                [wager.model_dump(mode="json") for wager in result.written]
                if outcome.rows_written else None
            ),
            added=outcome.wagers_added,
            flagged=outcome.flagged_wagers,
            rejected=outcome.rejected_items,
            graded=outcome.wagers_graded,
            rejection_reasons=outcome.rejection_reasons,
            duplicates=duplicate_lines,
            error=None,
            notification_text=outcome.receipt(),
        )
        await self._notify(submission.reply_to, outcome, None)

    def _schedule_sheet_retry(self, submission: Submission, *, notify: bool = True) -> None:
        if self._retry_active(submission.batch_id):
            return
        task = asyncio.create_task(
            self._retry_sheet_delivery(submission, notify=notify),
            name=f"sheet-retry-{submission.batch_id}",
        )
        self._sheet_retry_tasks.add(task)
        task.add_done_callback(self._sheet_retry_tasks.discard)

    def _retry_active(self, batch_id: str) -> bool:
        return any(task.get_name() == f"sheet-retry-{batch_id}" and not task.done()
                   for task in self._sheet_retry_tasks)

    async def _retry_sheet_delivery(self, submission: Submission, *, notify: bool = True) -> None:
        last_error: Exception | None = None
        for delay in self.SHEET_RETRY_DELAYS_SECONDS:
            await asyncio.sleep(delay)
            try:
                await self._resume_sheet_delivery(submission)
                return
            except SheetConflict as exc:
                self.database.update_batch(submission.batch_id, status="delivery_conflict",
                                           error=str(exc))
                await self._notify(submission.reply_to, None, exc)
                return
            except SheetSetupError as exc:
                batch = self.database.get_batch(submission.batch_id) or {}
                if not batch.get("rows"):
                    self.database.update_batch(submission.batch_id, status="failed",
                                               error=str(exc)[:1000])
                    if notify:
                        await self._notify(submission.reply_to, None, exc)
                    return
                last_error = exc
            except Exception as exc:
                last_error = exc
                LOGGER.warning("Sheet retry for %s failed: %s", submission.batch_id, exc)
                batch = self.database.get_batch(submission.batch_id)
                if batch:
                    self.database.update_batch(
                        submission.batch_id, status=batch["status"], error=str(exc)[:1000],
                    )
        error = last_error or TransientSheetError("Google Sheets remained unavailable")
        self.database.update_batch(
            submission.batch_id, status="unknown_write_outcome", error=str(error)[:1000],
        )
        if notify:
            await self._notify(submission.reply_to, None,
                               self._delayed_error(submission.batch_id, error))

    def _delayed_error(self, batch_id: str, error: Exception) -> DeliveryDelayed:
        batch = self.database.get_batch(batch_id) or {}
        rows = list(batch.get("rows") or [])
        if rows:
            where = (f"Couldn't confirm the write to Zac Wagers "
                     f"({format_row_list(rows)}).")
        else:
            where = "Couldn't reach Google Sheets; nothing from this upload is written yet."
        return DeliveryDelayed(
            f"{where} The bot keeps retrying on its own and will send the receipt "
            f"when it lands. Resending is safe; duplicates are skipped.\n"
            f"Batch: {batch_id} ({error})"
        )

    async def _retry_unconfirmed(self) -> None:
        """Keep finishing writes whose outcome is unknown, without a restart."""
        cutoff = time.time() - self.UNCONFIRMED_RETRY_SECONDS
        for batch in self.database.recoverable_batches():
            if batch["status"] != "unknown_write_outcome" or not batch["payload"]:
                continue
            if self._retry_active(batch["batch_id"]):
                continue
            try:
                updated = datetime.fromisoformat(str(batch["updated_at"])).timestamp()
            except (KeyError, TypeError, ValueError):
                updated = 0
            if updated > cutoff:
                continue
            self._schedule_sheet_retry(Submission.from_batch(batch), notify=False)

    async def _resume_sheet_delivery(self, submission: Submission) -> None:
        lock = self._delivery_locks.setdefault(submission.batch_id, asyncio.Lock())
        async with lock:
            batch = self.database.get_batch(submission.batch_id)
            if batch and batch["status"] in {"complete", "delivery_conflict"}:
                return
            await self._resume_delivery_locked(submission)

    async def _resume_delivery_locked(self, submission: Submission) -> None:
        while self._paused:
            await asyncio.sleep(1)
        batch = self.database.get_batch(submission.batch_id)
        if not batch or not batch["payload"]:
            raise RuntimeError("Saved sheet delivery payload is unavailable.")
        wagers = [SheetWager.model_validate(item) for item in batch["payload"]]
        rows = list(batch["rows"])
        duplicates = list(batch["duplicates"])
        if rows:
            await self.sheets.recover_many(rows, wagers)
            result = WriteResult(rows=rows, written=wagers)
        else:
            result = await self.sheets.write_many(
                wagers, on_plan=self._plan_recorder(submission.batch_id, wagers, duplicates),
            )
        await self._complete(submission, result, duplicates,
                             int(batch["rejected"]), list(batch["rejection_reasons"]))

    async def _recover(self) -> None:
        for batch in self.database.recoverable_batches():
            if batch.get("target_sheet", TARGET_SHEET) != TARGET_SHEET:
                # Work planned for another tab before this bot became Zac-only.
                # Its rows belong to that tab; never replay them into Zac Wagers.
                self.database.update_batch(
                    batch["batch_id"], status="failed",
                    error="Planned for another sheet tab; please resend the screenshots.",
                )
                continue
            submission = Submission.from_batch(batch)
            paths = submission.media_paths
            if batch["status"] in {"delivery", "writing", "unknown_write_outcome"} \
                    and batch["payload"]:
                try:
                    await self._resume_sheet_delivery(submission)
                except SheetConflict as exc:
                    self.database.update_batch(batch["batch_id"], status="delivery_conflict",
                                               error=str(exc))
                    await self._notify(batch.get("chat_id") or batch["telegram_user_id"], None, exc)
                except Exception as exc:
                    # Saved bets are never dropped: keep retrying the write.
                    LOGGER.warning("Recovery of %s failed: %s", batch["batch_id"], exc)
                    self.database.update_batch(
                        batch["batch_id"], status=batch["status"], error=str(exc)[:1000],
                    )
                    self._schedule_sheet_retry(
                        submission, notify=batch["status"] != "unknown_write_outcome",
                    )
                continue
            if batch["status"] == "parsed" or (paths and all(path.is_file() for path in paths)):
                if batch["status"] != "parsed":
                    self.database.update_batch(batch["batch_id"], status="queued")
                await self._enqueue(submission)
            else:
                self.database.update_batch(
                    batch["batch_id"],
                    status="failed",
                    error="Recovery media is unavailable; please resend the screenshots.",
                )

    async def _resume_holds(self) -> None:
        for batch in self.database.recoverable_batches():
            if batch["status"] != "budget_hold" or self.queue.full():
                continue
            if batch["batch_id"] in self._parse_tasks:
                continue
            budget = getattr(self.parser, "budget", None)
            if budget is None:
                continue
            model = getattr(self.parser, "primary_model", "")
            needed = budget.estimate_micros(model, max(1, len(batch["media_paths"])), 8_000)
            if self.database.monthly_cost_micros() + needed > budget.limit_micros:
                continue
            self.database.update_batch(batch["batch_id"], status="queued")
            await self._enqueue(Submission.from_batch(batch))

    async def _maintenance_loop(self) -> None:
        while True:
            await self._maintenance_cycle()
            await asyncio.sleep(60)

    async def _maintenance_cycle(self) -> None:
        async def local(operation, *args):
            operation(*args)

        operations = [
            ("heartbeat", lambda: local(
                self.database.set_setting, "worker_heartbeat", str(time.time())
            )),
            ("budget resumption", self._resume_holds),
            ("unconfirmed delivery retry", self._retry_unconfirmed),
            ("backup", lambda: asyncio.to_thread(
                self.database.backup_daily, self.media.work_dir.parent / "backups"
            )),
            ("database retention", lambda: local(
                self.database.cleanup, self.retention_days
            )),
            ("frame retention", lambda: asyncio.to_thread(
                self.cleanup_media, self.media.work_dir, self.database.recoverable_batches()
            )),
            ("upload retention", lambda: asyncio.to_thread(
                self.cleanup_media, self.media.work_dir.parent / "media",
                self.database.recoverable_batches()
            )),
        ]
        if self.maintenance_callback is not None:
            operations.append(("receipt delivery", self.maintenance_callback))
        for name, operation in operations:
            try:
                await operation()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOGGER.exception("Maintenance %s failed; will retry on the next cycle", name)

    def cleanup_media(self, media_root: Path, active: list[dict] | None = None) -> None:
        if not media_root.exists():
            return
        if active is None:
            active = self.database.recoverable_batches()
        protected_files = {
            Path(path).resolve() for batch in active for path in batch["media_paths"]
        }
        protected_directories = {
            (self.media.work_dir / batch["batch_id"]).resolve() for batch in active
        }
        cutoff = time.time() - self.retention_days * 86_400
        for path in media_root.rglob("*"):
            resolved = path.resolve()
            if resolved in protected_files or any(
                directory in resolved.parents for directory in protected_directories
            ):
                continue
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
        for path in sorted(media_root.rglob("*"), reverse=True):
            if path.is_dir() and not any(path.iterdir()):
                path.rmdir()
