import asyncio
import unittest
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from slipbot.telegram_app import (
    PREFIXED_COMMAND,
    VIDEO_REPLY,
    TelegramController,
    UploadModes,
)


class FakeTelegramFile:
    async def download_to_drive(self, path: Path) -> None:
        path.write_bytes(b"image")


class FakeTelegramPhoto:
    file_size = 5

    async def get_file(self):
        return FakeTelegramFile()


def _no_pending():
    return SimpleNamespace(get_pending_minus=lambda _user: False,
                           get_pending_live_ev=lambda _user: False,
                           get_pending_book=lambda _user: None)


def _controller(directory, service, database=None):
    controller = TelegramController(
        SimpleNamespace(
            data_dir=Path(directory),
            max_submissions_per_minute=5,
            max_upload_bytes=10_000,
            max_album_items=20,
        ),
        database or _no_pending(),
        service,
    )
    controller.application = SimpleNamespace(bot=SimpleNamespace(send_message=AsyncMock()))
    return controller


def _update(user_id=10, chat_id=None, **message_fields):
    replies = []
    fields = {"photo": None, "video": None, "document": None, "caption": None,
              "media_group_id": None}
    fields.update(message_fields)
    message = SimpleNamespace(**fields,
                              reply_text=AsyncMock(side_effect=lambda text: replies.append(text)))
    return SimpleNamespace(effective_user=SimpleNamespace(id=user_id),
                           effective_chat=SimpleNamespace(id=chat_id or user_id),
                           effective_message=message), replies


def _service(submitted):
    return SimpleNamespace(
        new_batch_id=lambda: "S-TEST",
        submit=AsyncMock(side_effect=lambda submission: submitted.append(submission) or True),
    )


class HandlerTests(unittest.TestCase):
    def test_edited_messages_are_never_resubmitted(self):
        from datetime import UTC, datetime

        from telegram import Chat, Message, PhotoSize, Update, User

        with TemporaryDirectory() as directory:
            controller = _controller(directory, SimpleNamespace())
            controller.settings.telegram_bot_token = "123:TEST"
            controller.settings.telegram_bot_api_url = None
            app = controller.build()
            message = Message(
                1, datetime.now(UTC), Chat(10, "private"), from_user=User(10, "z", False),
                photo=(PhotoSize("f", "u", 10, 10),), caption="/live",
            )
            handlers = [handler for group in app.handlers.values() for handler in group]
            new = Update(1, message=message)
            edited = Update(2, edited_message=message)
            self.assertTrue(any(handler.check_update(new) for handler in handlers))
            self.assertFalse(any(handler.check_update(edited) for handler in handlers))


class UploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_any_account_can_send_a_screenshot(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            update, replies = _update(user_id=555_000_111, photo=[FakeTelegramPhoto()])
            await controller.media(update, SimpleNamespace())
            self.assertEqual(len(submitted), 1)
            self.assertEqual(submitted[0].telegram_user_id, 555_000_111)
            self.assertEqual(replies, ["Screenshot received; reading it now."])

    async def test_videos_are_refused_without_downloading(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            for fields in ({"video": SimpleNamespace(get_file=AsyncMock())},
                           {"document": SimpleNamespace(mime_type="video/mp4",
                                                        get_file=AsyncMock())}):
                with self.subTest(fields=list(fields)):
                    update, replies = _update(**fields)
                    await controller.media(update, SimpleNamespace())
                    self.assertEqual(replies, [VIDEO_REPLY])
            self.assertEqual(submitted, [])
            self.assertEqual(list(Path(directory).rglob("*.mp4")), [])

    async def test_image_documents_are_accepted(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            document = SimpleNamespace(mime_type="image/png", file_name="slip.png", file_size=5,
                                       get_file=AsyncMock(return_value=FakeTelegramFile()))
            update, _replies = _update(document=document)
            await controller.media(update, SimpleNamespace())
            self.assertEqual(submitted[0].media_paths[0].suffix, ".png")

    async def _send_album(self, controller, count, *, group, caption=None, chat_id=None):
        with patch("slipbot.telegram_app.asyncio.sleep", AsyncMock()):
            for index in range(count):
                update, _replies = _update(photo=[FakeTelegramPhoto()], media_group_id=group,
                                           caption=caption if index == 0 else None,
                                           chat_id=chat_id)
                await controller.media(update, SimpleNamespace())
            await asyncio.gather(*list(controller._album_tasks))

    async def test_live_stays_on_for_everything_sent_within_30_seconds(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            controller.settings.max_submissions_per_minute = 50
            clock = [1000.0]
            with patch("slipbot.telegram_app.time.monotonic", lambda: clock[0]):
                # One screenshot with /live, then two more pieces, each within 30s.
                await self._send_album(controller, 1, group="a", caption="/live")
                clock[0] += 20
                await self._send_album(controller, 4, group="b")
                clock[0] += 25
                update, _replies = _update(photo=[FakeTelegramPhoto()])
                await controller.media(update, SimpleNamespace())
                # More than 30 seconds of quiet: back to ordinary bets.
                clock[0] += 31
                await self._send_album(controller, 2, group="c")
            self.assertEqual([(len(s.media_paths), s.live_ev) for s in submitted],
                             [(1, True), (4, True), (1, True), (2, False)])
            sent = [call.args[1] for call in
                    controller.application.bot.send_message.await_args_list]
            self.assertIn("/live kept from the screenshots you just sent", sent[1])

    async def test_a_new_command_or_a_plain_upload_ends_the_window(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            controller.settings.max_submissions_per_minute = 50
            clock = [1000.0]
            with patch("slipbot.telegram_app.time.monotonic", lambda: clock[0]):
                await self._send_album(controller, 2, group="a", caption="/live")
                clock[0] += 5
                await self._send_album(controller, 2, group="b", caption="/minus")
                clock[0] += 5
                await self._send_album(controller, 2, group="c")
                clock[0] += 40
                await self._send_album(controller, 2, group="d")
            self.assertEqual([(s.live_ev, s.minus) for s in submitted],
                             [(True, False), (False, True), (False, True), (False, False)])

    async def test_another_chat_does_not_inherit_the_mode(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            controller.settings.max_submissions_per_minute = 50
            await self._send_album(controller, 2, group="a", caption="/minus", chat_id=-100)
            await self._send_album(controller, 2, group="b", chat_id=10)
            self.assertEqual([(s.chat_id, s.minus) for s in submitted],
                             [(-100, True), (10, False)])

    async def test_a_selection_over_the_album_limit_is_split_not_dropped(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            controller.settings.max_submissions_per_minute = 50
            await self._send_album(controller, 25, group="a", caption="/live")
            self.assertEqual([(len(s.media_paths), s.live_ev) for s in submitted],
                             [(20, True), (5, True)])

    async def test_group_uploads_reply_in_the_group_and_stay_separate_from_dms(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            controller.settings.max_submissions_per_minute = 50
            with patch("slipbot.telegram_app.asyncio.sleep", AsyncMock()):
                for chat in (-100, 10, -100):
                    update, _replies = _update(photo=[FakeTelegramPhoto()],
                                               media_group_id=f"g{chat}", chat_id=chat)
                    await controller.media(update, SimpleNamespace())
                await asyncio.gather(*list(controller._album_tasks))
            self.assertEqual(sorted((s.chat_id, len(s.media_paths)) for s in submitted),
                             [(-100, 2), (10, 1)])
            chats = {call.args[0] for call in
                     controller.application.bot.send_message.await_args_list}
            self.assertEqual(chats, {-100, 10})

    async def test_large_album_counts_as_one_submission_and_keeps_every_image(self):
        with TemporaryDirectory() as directory:
            submitted = []
            controller = _controller(directory, _service(submitted))
            gate = asyncio.Event()

            async def hold_album_open(_seconds):
                await gate.wait()

            with patch("slipbot.telegram_app.asyncio.sleep", side_effect=hold_album_open):
                for _index in range(6):
                    update, replies = _update(photo=[FakeTelegramPhoto()],
                                              media_group_id="album-1",
                                              caption="/live" if _index == 0 else None)
                    await controller.media(update, SimpleNamespace())
                    self.assertNotIn("Upload rate limit reached; wait one minute and try again.",
                                     replies)
                gate.set()
                await asyncio.gather(*list(controller._album_tasks))

            self.assertEqual(len(submitted), 1)
            self.assertEqual(len(submitted[0].media_paths), 6)
            self.assertTrue(submitted[0].live_ev)
            controller.application.bot.send_message.assert_awaited_once_with(
                10, "Album received: 6 screenshots; reading them now.")

    async def test_superseded_album_timer_does_not_submit_early(self):
        controller = object.__new__(TelegramController)
        controller._albums = defaultdict(list, {10: [Path("a.jpg")]})
        controller._album_modes = {}
        controller._album_versions = defaultdict(int, {10: 2})
        controller.application = None
        controller._queue_submission = AsyncMock(return_value=True)
        with patch("slipbot.telegram_app.asyncio.sleep", new=AsyncMock()):
            await controller._flush_album(10, version=1)
        controller._queue_submission.assert_not_awaited()
        self.assertEqual(controller._albums[10], [Path("a.jpg")])


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_and_minus_set_the_next_upload_mode(self):
        database = SimpleNamespace(set_pending_live_ev=Mock(), set_pending_minus=Mock(),
                                   set_pending_book=Mock())
        controller = _controller("/tmp", None, database)
        update, replies = _update(user_id=77)
        await controller.live_ev(update, SimpleNamespace(args=[]))
        await controller.minus(update, SimpleNamespace(args=[]))
        database.set_pending_live_ev.assert_called_once_with(77)
        database.set_pending_minus.assert_called_once_with(77)
        # A command without a prefix clears any earlier one.
        database.set_pending_book.assert_called_with(77, None)
        self.assertIn("+3.5% EV", replies[0])
        self.assertIn("-6% EV", replies[1])

    async def test_minus_with_a_prefix_queues_the_account_prefix(self):
        database = SimpleNamespace(set_pending_minus=Mock(), set_pending_book=Mock())
        controller = _controller("/tmp", None, database)
        update, replies = _update(user_id=77)
        await controller.minus(update, SimpleNamespace(args=["abc"]))
        database.set_pending_book.assert_called_once_with(77, "ABC")
        database.set_pending_minus.assert_called_once_with(77)
        self.assertIn("ABC-<book>", replies[0])

    async def test_book_sets_only_the_prefix(self):
        database = SimpleNamespace(set_pending_book=Mock(), clear_pending_modes=Mock())
        controller = _controller("/tmp", None, database)
        update, replies = _update(user_id=77)
        await controller.book(update, SimpleNamespace(args=["xyz"]))
        database.set_pending_book.assert_called_once_with(77, "XYZ")
        database.clear_pending_modes.assert_called_once_with(77)
        self.assertIn("XYZ-DK", replies[0])

    async def test_a_bad_prefix_is_refused_and_nothing_is_queued(self):
        database = SimpleNamespace(set_pending_minus=Mock(), set_pending_book=Mock())
        controller = _controller("/tmp", None, database)
        update, replies = _update(user_id=77)
        await controller.minus(update, SimpleNamespace(args=["j.h.m!"]))
        database.set_pending_minus.assert_not_called()
        database.set_pending_book.assert_not_called()
        self.assertIn("Not a prefix", replies[0])

    async def test_menu_form_with_underscore_sets_mode_and_prefix(self):
        database = SimpleNamespace(set_pending_live_ev=Mock(), set_pending_minus=Mock(),
                                   set_pending_book=Mock())
        controller = _controller("/tmp", None, database)
        update, replies = _update(user_id=77, text="/live_abc@SlipbotBot")
        await controller.prefixed_command(update, SimpleNamespace(args=None))
        update2, _ = _update(user_id=77, text="/MINUS_xyz")
        await controller.prefixed_command(update2, SimpleNamespace(args=None))
        database.set_pending_live_ev.assert_called_once_with(77)
        database.set_pending_minus.assert_called_once_with(77)
        self.assertEqual([c.args for c in database.set_pending_book.call_args_list],
                         [(77, "ABC"), (77, "XYZ")])
        self.assertIn("ABC-<book>", replies[0])

    def test_prefixed_command_pattern_matches_only_mode_commands(self):
        for text in ("/live_abc", "/minus_abc extra", "/book_xyz@Bot"):
            with self.subTest(text=text):
                self.assertIsNotNone(PREFIXED_COMMAND.match(text))
        for text in ("/live", "/livejhm", "/status_x", "live_abc", "/live_"):
            with self.subTest(text=text):
                self.assertIsNone(PREFIXED_COMMAND.match(text))


class CaptionModeTests(unittest.TestCase):
    def test_a_caption_can_carry_the_account_prefix(self):
        self.assertEqual(TelegramController.caption_modes("/minus abc"),
                         UploadModes(minus=True, book_prefix="ABC"))
        self.assertEqual(TelegramController.caption_modes("/book xyz"),
                         UploadModes(book_prefix="XYZ"))
        self.assertEqual(TelegramController.caption_modes("/minus_abc"),
                         UploadModes(minus=True, book_prefix="ABC"))
        self.assertEqual(TelegramController.caption_modes("/live_xyz@SlipbotBot"),
                         UploadModes(live_ev=True, book_prefix="XYZ"))
        self.assertEqual(TelegramController.caption_modes("/live nonsense!!"),
                         UploadModes(live_ev=True))

    def test_only_live_and_minus_change_an_upload(self):
        self.assertEqual(TelegramController.caption_modes("/live"), UploadModes(live_ev=True))
        self.assertEqual(TelegramController.caption_modes("/minus"),
                         UploadModes(minus=True))
        for caption in (None, "", "/sam", "/zaclive", "tonight's bets"):
            with self.subTest(caption=caption):
                self.assertEqual(TelegramController.caption_modes(caption), UploadModes())

    def test_bot_username_suffix_and_caption_notes_are_supported(self):
        self.assertEqual(TelegramController.caption_modes("/LIVE@SlipbotBot tonight"),
                         UploadModes(live_ev=True))


class ProgressMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_progress_edits_one_message_instead_of_spamming(self):
        controller = object.__new__(TelegramController)
        controller._progress_messages = defaultdict(dict)
        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=42)),
            edit_message_text=AsyncMock(),
        )
        controller.application = SimpleNamespace(bot=bot)

        await controller.progress_callback(10, "S-1", "Reading...")
        await controller.progress_callback(10, "S-1", "Still reading...")

        bot.send_message.assert_awaited_once_with(10, "Reading...")
        bot.edit_message_text.assert_awaited_once_with(
            chat_id=10, message_id=42, text="Still reading..."
        )


if __name__ == "__main__":
    unittest.main()
