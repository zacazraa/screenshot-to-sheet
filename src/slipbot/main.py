from __future__ import annotations

import argparse
import logging
from pathlib import Path

from openai import AsyncOpenAI
from telegram import BotCommand, Update

from .budget import BudgetManager
from .config import Settings
from .database import Database
from .media import MediaProcessor
from .parser import BetslipParser
from .runtime_lock import RuntimeLock
from .service import WagerService
from .sheets import GoogleSheetsWriter
from .telegram_app import TelegramController

# Every upload goes to one tab. This is deliberately not configurable, so an
# old GOOGLE_SHEET_NAME left in a deployed .env cannot redirect the bot.
SHEET_NAME = "Zac Wagers"


def build_runtime(settings: Settings):
    settings.validate_runtime()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    database = Database(settings.data_dir / "slipbot.sqlite3")
    database.ensure_owner_and_admins(settings.owner_telegram_id, settings.admin_telegram_ids)
    controller = TelegramController(settings, database)
    budget = BudgetManager(database, settings.monthly_ai_budget_cents)
    parser = BetslipParser(
        AsyncOpenAI(api_key=settings.openai_api_key, max_retries=0),
        budget,
        settings.primary_model,
        settings.fallback_model,
        settings.parser_instructions_file,
        settings.ai_request_timeout_seconds,
    )
    media = MediaProcessor(settings.data_dir / "frames", settings.max_image_pixels)
    sheets = GoogleSheetsWriter.from_service_account(
        str(settings.google_service_account_file),
        settings.active_spreadsheet_id,
        SHEET_NAME,
    )
    service = WagerService(
        database,
        media,
        parser,
        sheets,
        settings.media_retention_days,
        controller.outcome_callback,
        controller.progress_callback,
        settings.max_queue_size,
        settings.max_queued_batches_per_user,
        settings.parser_workers,
        settings.timezone,
    )
    parser.request_cache = database
    service.maintenance_callback = controller.flush_notifications
    controller.bind_service(service)
    application = controller.build()

    async def post_init(_application) -> None:
        database.recover_ai_reservations()
        service.start()
        await _application.bot.set_my_commands(
            [
                BotCommand("live", "Next upload: Fair odds at +3.5% EV"),
                BotCommand("minus", "Next upload: Fair odds at -6% EV"),
                BotCommand("live_abc", "Live +3.5% EV, Book ABC-<book>"),
                BotCommand("minus_abc", "Minus -6% EV, Book ABC-<book>"),
            ]
        )

    async def post_shutdown(_application) -> None:
        await service.stop()
        database.close()

    application.post_init = post_init
    application.post_shutdown = post_shutdown
    return application


def main() -> None:
    argument_parser = argparse.ArgumentParser()
    argument_parser.add_argument("--env-file", type=Path)
    args = argument_parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx logs complete request URLs at INFO. Telegram embeds the bot token
    # in its API URL, so transport request logging must never be enabled here.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    settings = Settings.load(args.env_file)
    runtime_lock = RuntimeLock(settings.data_dir / "runtime.lock")
    try:
        application = build_runtime(settings)
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        runtime_lock.close()


if __name__ == "__main__":
    main()
