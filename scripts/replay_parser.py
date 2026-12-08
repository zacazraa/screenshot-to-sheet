#!/usr/bin/env python3
"""Replay local screenshots through the parser without writing to Google Sheets."""

from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
from pathlib import Path

from openai import AsyncOpenAI

from slipbot.budget import BudgetManager
from slipbot.config import Settings
from slipbot.database import Database
from slipbot.parser import BetslipParser


async def replay(env_file: Path, media_paths: list[Path]) -> None:
    settings = Settings.load(env_file)
    with tempfile.TemporaryDirectory(prefix="slipbot-parser-replay-") as directory:
        database = Database(Path(directory) / "evaluation.sqlite3")
        try:
            parser = BetslipParser(
                AsyncOpenAI(api_key=settings.openai_api_key, max_retries=0),
                BudgetManager(database, settings.monthly_ai_budget_cents),
                settings.primary_model,
                settings.fallback_model,
                settings.parser_instructions_file,
                settings.ai_request_timeout_seconds,
            )
            wagers, unread, warnings = await parser.parse("EVAL-REPLAY", media_paths)
            print(
                json.dumps(
                    {
                        "wagers": [wager.model_dump(mode="json") for wager in wagers],
                        "unread_cards": unread,
                        "warnings": warnings,
                    },
                    indent=2,
                )
            )
        finally:
            database.close()


def main() -> None:
    argument_parser = argparse.ArgumentParser()
    argument_parser.add_argument("--env-file", type=Path, required=True)
    argument_parser.add_argument("media", nargs="+", type=Path)
    args = argument_parser.parse_args()
    asyncio.run(replay(args.env_file, args.media))


if __name__ == "__main__":
    main()
