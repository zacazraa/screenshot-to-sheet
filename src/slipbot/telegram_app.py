from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from telegram import Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .book_codes import normalize_prefix
from .budget import BudgetExceeded
from .config import Settings
from .database import Database
from .models import BatchOutcome
from .ocr import tesseract_binary
from .service import DeliveryDelayed, Submission, SubmissionRejected, WagerService
from .sheets import SheetConflict, SheetSetupError

LOGGER = logging.getLogger(__name__)

HELP_TEXT = (
    "Send screenshots of your bets (one or an album). They go into Zac Wagers.\n\n"
    "/live - next upload gets Fair odds at +3.5% EV\n"
    "/minus - next upload gets Fair odds at -6% EV\n"
    "/book abc - next upload's Book gets the ABC- prefix (ABC-DK, ABC-CZR, ...)\n\n"
    "Add the prefix to a mode too: /minus abc or /live xyz (or /live_abc, "
    "/minus_abc from the / menu). You can also type any "
    "of these as the photo caption. Everything you send within 30 seconds after that "
    "stays in the same mode.\n"
    "Without a prefix, Book is left blank with a note naming the sportsbook "
    "(Kalshi, Novig, BookMaker and BetOnline are always filled). Bets already in the "
    "sheet are skipped as duplicates."
)
BOOK_PREFIX_HELP = "Prefixes are 2-6 letters or numbers, e.g. /minus abc or /book xyz."
VIDEO_REPLY = "Screenshots only - videos aren't supported. Please send screenshots."
ALBUM_SETTLE_SECONDS = 4
# After a /live or /minus upload, screenshots the same person sends in the same
# chat within this many seconds of their previous screenshot keep that mode, so
# a selection sent in several pieces (or split by Telegram) is all one mode.
MODE_CARRY_SECONDS = 30


AlbumKey = tuple[int, int]  # (chat id, user id)

# Telegram menu commands cannot contain spaces, so "/live abc" is also "/live_abc".
PREFIXED_COMMAND = re.compile(r"^/(live|minus|book)_([a-z0-9]+)(?:@\w+)?(?:\s|$)", re.I)


@dataclass(frozen=True)
class UploadModes:
    minus: bool = False
    live_ev: bool = False
    book_prefix: str | None = None


def parse_book_prefix(text: str | None) -> str | None:
    """'abc' -> 'ABC'. Raises ValueError for anything that is not a prefix."""
    if text is None or not text.strip():
        return None
    prefix = normalize_prefix(text)
    if len(prefix) > 6 or prefix != text.strip().upper().replace("-", ""):
        raise ValueError(text)
    return prefix


def failure_text(error: Exception | None) -> str:
    """User wording for an upload that did not produce a receipt."""
    if error is None:
        return "Upload finished."
    if isinstance(error, DeliveryDelayed):
        return str(error)
    if isinstance(error, BudgetExceeded):
        return ("On hold: the monthly AI budget is used up. This upload is saved and "
                "will be read automatically once budget is available. No need to resend.")
    if isinstance(error, SheetSetupError):
        return (f"Not written: {error}\nNothing from this upload was written. Fix the "
                "sheet, then resend the screenshots.")
    if isinstance(error, SheetConflict):
        return (f"Not written: {error}\nThe planned rows changed before the write could "
                "be confirmed. Check Zac Wagers, then resend if the bets are missing.")
    return (f"Upload failed: {error}\nNothing from it was written. Please resend "
            "the screenshots.")


class TelegramController:
    def __init__(
        self,
        settings: Settings,
        database: Database,
        service: WagerService | None = None,
    ) -> None:
        self.settings = settings
        self.database = database
        self.service = service
        self.application: Application | None = None
        # Telegram splits selections above ten images into multiple media-group
        # IDs. Debounce by user so one selection remains one logical batch.
        # Keyed by (chat, user): the same person posting in a group and in
        # their DM at once sends two selections, not one.
        self._albums: dict[AlbumKey, list[Path]] = defaultdict(list)
        self._album_started: dict[AlbumKey, float] = {}
        self._album_last_item: dict[AlbumKey, float] = {}
        # (chat, user) -> (mode, deadline) continuing a split /live or /minus selection.
        self._mode_carry: dict[AlbumKey, tuple[UploadModes, float]] = {}
        self._album_modes: dict[AlbumKey, UploadModes] = {}
        self._album_versions: dict[AlbumKey, int] = defaultdict(int)
        self._album_tasks: set[asyncio.Task] = set()
        self._progress_messages: dict[str, dict[int, int]] = defaultdict(dict)
        self._upload_times: dict[int, deque[float]] = defaultdict(deque)
        self._notification_lock = asyncio.Lock()

    def bind_service(self, service: WagerService) -> None:
        self.service = service

    def build(self) -> Application:
        builder = ApplicationBuilder().token(self.settings.telegram_bot_token)
        if self.settings.telegram_bot_api_url:
            builder = builder.base_url(f"{self.settings.telegram_bot_api_url}/bot").base_file_url(
                f"{self.settings.telegram_bot_api_url}/file/bot"
            )
        app = builder.build()
        # Editing an old message (e.g. its caption) must never re-submit it.
        new = filters.UpdateType.MESSAGE
        app.add_handler(CommandHandler("start", self.help, filters=new))
        app.add_handler(CommandHandler("help", self.help, filters=new))
        app.add_handler(CommandHandler("live", self.live_ev, filters=new))
        app.add_handler(CommandHandler("minus", self.minus, filters=new))
        app.add_handler(CommandHandler("book", self.book, filters=new))
        app.add_handler(CommandHandler("status", self.status, filters=new))
        app.add_handler(MessageHandler(
            new & filters.TEXT & filters.Regex(PREFIXED_COMMAND), self.prefixed_command,
        ))
        app.add_handler(MessageHandler(
            new & (filters.PHOTO | filters.VIDEO | filters.Document.ALL), self.media,
        ))
        self.application = app
        return app

    async def outcome_callback(
        self, user_id: int, outcome: BatchOutcome | None, error: Exception | None
    ) -> None:
        if not self.application:
            return
        # Successful receipts were committed with the batch completion. Re-enqueueing
        # here could duplicate a receipt already flushed by maintenance.
        if error or outcome is None:
            text = failure_text(error)
            notification_id = uuid.uuid4().hex
            for recipient in self.database.admin_ids() | {user_id}:
                self.database.enqueue_notification(
                    f"{notification_id}:{recipient}", recipient, text
                )
        await self.flush_notifications()
        if outcome:
            self._progress_messages.pop(outcome.batch_id, None)

    async def flush_notifications(self):
        async with self._notification_lock:
            await self._flush_notifications_locked()

    async def _flush_notifications_locked(self):
        if not self.application:
            return
        # A persisted outbox retries failed recipients without resending to those
        # already notified. A lost Telegram response may cause one duplicate receipt.
        for item in self.database.pending_notifications():
            try:
                await self.application.bot.send_message(item["recipient"], item["message"])
            except (Forbidden, BadRequest) as exc:
                # Blocked the bot, deleted the account, or never started a chat:
                # retrying can never succeed.
                LOGGER.warning("Dropping receipt for %s: %s", item["recipient"], exc)
                self.database.delivered_notification(item["notification_id"])
            except Exception:
                LOGGER.exception("Unable to send receipt to %s", item["recipient"])
                self.database.failed_notification(item["notification_id"])
            else:
                self.database.delivered_notification(item["notification_id"])

    async def progress_callback(self, user_id: int, batch_id: str, text: str) -> None:
        if not self.application:
            return
        message_id = self._progress_messages[batch_id].get(user_id)
        try:
            if message_id:
                await self.application.bot.edit_message_text(
                    chat_id=user_id, message_id=message_id, text=text
                )
            else:
                message = await self.application.bot.send_message(user_id, text)
                self._progress_messages[batch_id][user_id] = message.message_id
        except Exception:
            LOGGER.exception("Unable to update progress for %s", user_id)

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(HELP_TEXT)

    async def _command_prefix(self, update: Update, context) -> tuple[bool, str | None]:
        """The prefix typed after a command; replies and returns False when invalid."""
        args = list(getattr(context, "args", None) or [])
        try:
            prefix = parse_book_prefix(" ".join(args)) if args else None
        except ValueError:
            await update.effective_message.reply_text(
                f"Not a prefix: {' '.join(args)}. {BOOK_PREFIX_HELP}")
            return False, None
        # Every command replaces the previous prefix, so a stale one never applies.
        self.database.set_pending_book(update.effective_user.id, prefix)
        return True, prefix

    @staticmethod
    def _prefix_note(prefix: str | None) -> str:
        return f" Book: {prefix}-<book>." if prefix else ""

    async def minus(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        valid, prefix = await self._command_prefix(update, context)
        if not valid:
            return
        self.database.set_pending_minus(update.effective_user.id)
        await update.effective_message.reply_text(
            "Minus on: your next upload (within 30 minutes) gets Fair odds at -6% EV."
            + self._prefix_note(prefix)
        )

    async def live_ev(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        valid, prefix = await self._command_prefix(update, context)
        if not valid:
            return
        self.database.set_pending_live_ev(update.effective_user.id)
        await update.effective_message.reply_text(
            "Live on: your next upload (within 30 minutes) gets Fair odds at +3.5% EV "
            "and today's date." + self._prefix_note(prefix)
        )

    async def book(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not getattr(context, "args", None):
            await update.effective_message.reply_text(f"Which prefix? {BOOK_PREFIX_HELP}")
            return
        valid, prefix = await self._command_prefix(update, context)
        if not valid:
            return
        self.database.clear_pending_modes(update.effective_user.id)
        await update.effective_message.reply_text(
            f"Book prefix {prefix}: your next upload (within 30 minutes) is written as "
            f"{prefix}-DK, {prefix}-CZR, ..."
        )

    async def prefixed_command(self, update: Update, context) -> None:
        """/live_abc, /minus_abc, /book_xyz: the menu form of "/live abc"."""
        match = PREFIXED_COMMAND.match(update.effective_message.text or "")
        if not match:
            return
        handler = {"live": self.live_ev, "minus": self.minus, "book": self.book}
        await handler[match.group(1).lower()](update, SimpleNamespace(args=[match.group(2)]))

    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        # Operational detail for the owner and admins; not advertised in /help.
        if update.effective_user.id not in self.database.admin_ids():
            await update.effective_message.reply_text(HELP_TEXT)
            return
        service = self._require_service()
        cost = self.database.monthly_cost_micros() / 1_000_000
        budget = self.settings.monthly_ai_budget_cents / 100
        mode = "LIVE" if self.settings.live_mode else "TEST COPY"
        status_counts = self.database.batch_status_counts()
        free_bytes = shutil.disk_usage(self.settings.data_dir).free
        await update.effective_message.reply_text(
            f"Mode: {mode}\nHealthy: {service.healthy}\n"
            f"Queued uploads: {service.queue.qsize()}\n"
            f"AI cost this month: ${cost:.2f} of ${budget:.2f} cap\n"
            f"Unknown write outcomes: {status_counts.get('unknown_write_outcome', 0)}\n"
            f"Write conflicts: {status_counts.get('delivery_conflict', 0)}\n"
            f"Free disk: {free_bytes / 1_073_741_824:.1f} GB\n"
            f"Sportsbook text check (Tesseract): {'on' if tesseract_binary() else 'off'}"
        )

    async def media(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user_id = update.effective_user.id
        message = update.effective_message
        modes = self.caption_modes(message.caption)
        file_object = None
        suffix = ".jpg"
        upload_size = None
        if message.video or (
            message.document and (message.document.mime_type or "").startswith("video/")
        ):
            await message.reply_text(VIDEO_REPLY)
            return
        if message.photo:
            upload_size = message.photo[-1].file_size
            file_object = await message.photo[-1].get_file()
        elif message.document and (message.document.mime_type or "").startswith("image/"):
            upload_size = message.document.file_size
            file_object = await message.document.get_file()
            suffix = Path(message.document.file_name or "image.jpg").suffix or ".jpg"
        if not file_object:
            await message.reply_text("Please send a screenshot of the bet.")
            return
        is_album_item = bool(message.media_group_id)
        chat = getattr(update, "effective_chat", None)
        chat_id = chat.id if chat is not None else user_id
        key: AlbumKey = (chat_id, user_id)
        if (not is_album_item or not self._albums[key]) and not self._claim_submission_slot(
            user_id
        ):
            await message.reply_text("Upload rate limit reached; wait one minute and try again.")
            return
        if upload_size and upload_size > self.settings.max_upload_bytes:
            await message.reply_text(
                f"Upload is too large; maximum is {self.settings.max_upload_bytes // 1_048_576} MB."
            )
            return
        media_dir = self.settings.data_dir / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        required_bytes = (upload_size or self.settings.max_upload_bytes) + 2 * 1024**3
        if shutil.disk_usage(media_dir).free < required_bytes:
            await message.reply_text("Storage is temporarily full; please try again later.")
            return
        local_path = media_dir / f"{uuid.uuid4().hex}{suffix}"
        try:
            await file_object.download_to_drive(local_path)
        except BaseException:
            local_path.unlink(missing_ok=True)
            raise
        if local_path.stat().st_size > self.settings.max_upload_bytes:
            local_path.unlink(missing_ok=True)
            await message.reply_text("Downloaded upload exceeded the configured size limit.")
            return
        if is_album_item:
            if len(self._albums[key]) >= self.settings.max_album_items:
                # A full batch goes now; the rest of the selection starts the
                # next one and keeps its /live or /minus through the carry.
                self._album_versions[key] += 1
                await self._send_album(key)
            now = time.monotonic()
            self._album_started.setdefault(key, now)
            self._album_last_item[key] = now
            self._albums[key].append(local_path)
            if modes != UploadModes():
                self._album_modes[key] = modes
            # Each new image restarts the settle timer. Superseded timers simply
            # find a newer version and exit; nothing is cancelled mid-submission.
            self._album_versions[key] += 1
            task = asyncio.create_task(self._flush_album(key, self._album_versions[key]))
            self._album_tasks.add(task)
            task.add_done_callback(self._album_tasks.discard)
            return
        now = time.monotonic()
        modes, carried = self._resolve_modes(key, modes, now)
        try:
            await self._queue_submission(user_id, [local_path], modes, chat_id=chat_id)
        except SubmissionRejected as exc:
            await message.reply_text(str(exc))
            return
        self._update_carry(key, modes, now)
        await message.reply_text(
            "Screenshot received; reading it now." + self._carry_label(modes, carried)
        )

    async def _flush_album(self, key: AlbumKey, version: int) -> None:
        await asyncio.sleep(ALBUM_SETTLE_SECONDS)
        if self._album_versions[key] != version:
            return
        await self._send_album(key)

    async def _send_album(self, key: AlbumKey) -> None:
        chat_id, user_id = key
        paths = self._albums.pop(key, [])
        modes = self._album_modes.pop(key, UploadModes())
        started = self._album_started.pop(key, time.monotonic())
        last_item = self._album_last_item.pop(key, started)
        if not paths:
            return
        modes, carried = self._resolve_modes(key, modes, started)
        try:
            await self._queue_submission(user_id, paths, modes, chat_id=chat_id)
        except SubmissionRejected as exc:
            await self._say(chat_id, str(exc))
            return
        self._update_carry(key, modes, last_item)
        await self._say(chat_id, f"Album received: {len(paths)} screenshots; reading them now."
                        + self._carry_label(modes, carried))

    async def _say(self, chat_id: int, text: str) -> None:
        """An acknowledgement; failing to send one must never lose the upload."""
        if not self.application:
            return
        try:
            await self.application.bot.send_message(chat_id, text)
        except Exception:
            LOGGER.warning("Unable to acknowledge an upload in chat %s", chat_id, exc_info=True)

    def _resolve_modes(
        self, key: AlbumKey, modes: UploadModes, arrived: float,
    ) -> tuple[UploadModes, bool]:
        """Caption first, then a typed /live, /minus or /book, then the last 30 seconds' mode."""
        if modes != UploadModes():
            return modes, False
        user_id = key[1]
        prefix = self.database.get_pending_book(user_id)
        if self.database.get_pending_minus(user_id):
            return UploadModes(minus=True, book_prefix=prefix), False
        if self.database.get_pending_live_ev(user_id):
            return UploadModes(live_ev=True, book_prefix=prefix), False
        if prefix:
            return UploadModes(book_prefix=prefix), False
        carry = self._mode_carry.get(key)
        if carry and arrived <= carry[1]:
            return carry[0], True
        return modes, False

    def _update_carry(self, key: AlbumKey, modes: UploadModes, last: float) -> None:
        # Every moded upload restarts the window; an ordinary one ends it.
        if modes != UploadModes():
            self._mode_carry[key] = (modes, last + MODE_CARRY_SECONDS)
        else:
            self._mode_carry.pop(key, None)

    @staticmethod
    def _carry_label(modes: UploadModes, carried: bool) -> str:
        if not carried:
            return ""
        name = "/minus" if modes.minus else "/live" if modes.live_ev else "/book"
        if modes.book_prefix:
            name += f" {modes.book_prefix.lower()}"
        return f"\n{name} kept from the screenshots you just sent."

    def _claim_submission_slot(self, user_id: int) -> bool:
        now = time.monotonic()
        recent = self._upload_times[user_id]
        while recent and recent[0] <= now - 60:
            recent.popleft()
        if len(recent) >= self.settings.max_submissions_per_minute:
            return False
        recent.append(now)
        return True

    async def _queue_submission(
        self, user_id: int, paths: list[Path], modes: UploadModes, *, chat_id: int | None = None,
    ) -> bool:
        service = self._require_service()
        return await service.submit(
            Submission(
                batch_id=service.new_batch_id(),
                telegram_user_id=user_id,
                media_paths=paths,
                minus=modes.minus,
                live_ev=modes.live_ev,
                chat_id=chat_id,
                book_prefix=modes.book_prefix,
            )
        )

    @staticmethod
    def caption_modes(caption: str | None) -> UploadModes:
        tokens = (caption or "").split()
        if not tokens:
            return UploadModes()
        command = tokens[0].split("@", maxsplit=1)[0].casefold()
        prefix_text = tokens[1] if len(tokens) > 1 else None
        if match := PREFIXED_COMMAND.match(tokens[0]):
            command, prefix_text = f"/{match.group(1).casefold()}", match.group(2)
        try:
            prefix = parse_book_prefix(prefix_text)
        except ValueError:
            prefix = None
        return {
            "/live": UploadModes(live_ev=True, book_prefix=prefix),
            "/minus": UploadModes(minus=True, book_prefix=prefix),
            "/book": UploadModes(book_prefix=prefix),
        }.get(command, UploadModes())

    def _require_service(self) -> WagerService:
        if not self.service:
            raise RuntimeError("Wager service has not been attached")
        return self.service
