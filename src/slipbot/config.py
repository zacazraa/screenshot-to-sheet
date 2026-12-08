from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


def _int_set(value: str | None) -> frozenset[int]:
    if not value:
        return frozenset()
    return frozenset(int(item.strip()) for item in value.split(",") if item.strip())


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    telegram_api_id: str
    telegram_api_hash: str
    telegram_bot_api_url: str
    owner_telegram_id: int
    admin_telegram_ids: frozenset[int]
    openai_api_key: str
    primary_model: str
    fallback_model: str
    monthly_ai_budget_cents: int
    google_service_account_file: Path
    google_spreadsheet_id: str
    google_test_spreadsheet_id: str
    live_mode: bool
    data_dir: Path
    parser_instructions_file: Path
    media_retention_days: int
    max_upload_bytes: int
    max_queue_size: int
    max_queued_batches_per_user: int
    ai_request_timeout_seconds: int
    max_image_pixels: int
    max_album_items: int
    max_submissions_per_minute: int
    timezone: str
    parser_workers: int = 2

    @property
    def active_spreadsheet_id(self) -> str:
        if self.live_mode:
            return self.google_spreadsheet_id
        return self.google_test_spreadsheet_id

    @classmethod
    def load(cls, env_file: str | Path | None = None) -> Settings:
        if env_file:
            load_dotenv(Path(env_file), override=True)
        else:
            load_dotenv(override=False)

        data_dir = Path(os.getenv("DATA_DIR", "./data")).expanduser().resolve()
        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            telegram_api_id=os.getenv("TELEGRAM_API_ID", ""),
            telegram_api_hash=os.getenv("TELEGRAM_API_HASH", ""),
            telegram_bot_api_url=os.getenv("TELEGRAM_BOT_API_URL", "http://127.0.0.1:8081").rstrip(
                "/"
            ),
            owner_telegram_id=int(os.getenv("OWNER_TELEGRAM_ID", "0")),
            admin_telegram_ids=_int_set(os.getenv("ADMIN_TELEGRAM_IDS")),
            openai_api_key=os.getenv("OPENAI_API_KEY", ""),
            primary_model=os.getenv("OPENAI_PRIMARY_MODEL", "gpt-5.6-luna"),
            fallback_model=os.getenv("OPENAI_FALLBACK_MODEL", "gpt-5.6-luna"),
            monthly_ai_budget_cents=int(os.getenv("MONTHLY_AI_BUDGET_CENTS", "500")),
            google_service_account_file=Path(
                os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "")
            ).expanduser(),
            google_spreadsheet_id=os.getenv("GOOGLE_SPREADSHEET_ID", ""),
            google_test_spreadsheet_id=os.getenv("GOOGLE_TEST_SPREADSHEET_ID", ""),
            live_mode=_bool(os.getenv("LIVE_MODE"), False),
            data_dir=data_dir,
            parser_instructions_file=Path(
                os.getenv("PARSER_INSTRUCTIONS_FILE", "./config/parser-contract.md")
            ).expanduser(),
            media_retention_days=int(os.getenv("MEDIA_RETENTION_DAYS", "7")),
            max_upload_bytes=int(os.getenv("MAX_UPLOAD_BYTES", str(100 * 1024 * 1024))),
            max_queue_size=int(os.getenv("MAX_QUEUE_SIZE", "20")),
            parser_workers=int(os.getenv("PARSER_WORKERS", "2")),
            max_queued_batches_per_user=int(
                os.getenv("MAX_QUEUED_BATCHES_PER_USER", "3")
            ),
            ai_request_timeout_seconds=int(os.getenv("AI_REQUEST_TIMEOUT_SECONDS", "180")),
            max_image_pixels=int(os.getenv("MAX_IMAGE_PIXELS", "40000000")),
            max_album_items=int(os.getenv("MAX_ALBUM_ITEMS", "20")),
            max_submissions_per_minute=int(
                os.getenv("MAX_SUBMISSIONS_PER_MINUTE", "30")
            ),
            timezone=os.getenv("TIMEZONE", "America/New_York"),
        )

    def validate_runtime(self) -> None:
        luna = "gpt-5.6-luna"
        if self.primary_model != luna or self.fallback_model != luna:
            # Cost policy is intentionally fail-closed: a stale deployment must
            # stop rather than silently route an accuracy audit to an expensive model.
            raise RuntimeError(
                "OPENAI_PRIMARY_MODEL and OPENAI_FALLBACK_MODEL must use gpt-5.6-luna"
            )
        missing: list[str] = []
        for name, value in (
            ("TELEGRAM_BOT_TOKEN", self.telegram_bot_token),
            ("TELEGRAM_API_ID", self.telegram_api_id),
            ("TELEGRAM_API_HASH", self.telegram_api_hash),
            ("OWNER_TELEGRAM_ID", self.owner_telegram_id),
            ("OPENAI_API_KEY", self.openai_api_key),
            ("GOOGLE_SERVICE_ACCOUNT_FILE", str(self.google_service_account_file)),
            ("active Google spreadsheet ID", self.active_spreadsheet_id),
        ):
            if not value:
                missing.append(name)
        if missing:
            raise RuntimeError("Missing required runtime configuration: " + ", ".join(missing))
        if not self.google_service_account_file.is_file():
            raise RuntimeError(
                f"Google service-account file not found: {self.google_service_account_file}"
            )
        for name, value in (
            ("MONTHLY_AI_BUDGET_CENTS", self.monthly_ai_budget_cents),
            ("MEDIA_RETENTION_DAYS", self.media_retention_days),
            ("MAX_UPLOAD_BYTES", self.max_upload_bytes),
            ("MAX_QUEUE_SIZE", self.max_queue_size),
            ("PARSER_WORKERS", self.parser_workers),
            ("MAX_QUEUED_BATCHES_PER_USER", self.max_queued_batches_per_user),
            ("AI_REQUEST_TIMEOUT_SECONDS", self.ai_request_timeout_seconds),
            ("MAX_IMAGE_PIXELS", self.max_image_pixels),
            ("MAX_ALBUM_ITEMS", self.max_album_items),
            ("MAX_SUBMISSIONS_PER_MINUTE", self.max_submissions_per_minute),
        ):
            if value <= 0:
                raise RuntimeError(f"{name} must be positive")
