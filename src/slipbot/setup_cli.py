from __future__ import annotations

import getpass
from pathlib import Path

from dotenv import dotenv_values, set_key


def _ask(label: str, current: str, *, secret: bool = False) -> str:
    shown = "saved" if secret and current else current
    prompt = f"{label}" + (f" [{shown}]" if shown else "") + ": "
    value = getpass.getpass(prompt) if secret else input(prompt)
    return value.strip() or current


def main() -> None:
    install_dir = Path("/Library/Application Support/SlipbotWagerBot")
    env_file = install_dir / ".env"
    if not env_file.is_file():
        raise SystemExit(f"Configuration file not found: {env_file}")
    current = {key: value or "" for key, value in dotenv_values(env_file).items()}
    questions = (
        ("TELEGRAM_BOT_TOKEN", "Telegram bot token", True),
        ("TELEGRAM_API_ID", "Telegram API ID", False),
        ("TELEGRAM_API_HASH", "Telegram API hash", True),
        ("OWNER_TELEGRAM_ID", "Your Telegram numeric user ID", False),
        ("ADMIN_TELEGRAM_IDS", "Other admin IDs, comma-separated (optional)", False),
        ("OPENAI_API_KEY", "OpenAI API key", True),
        ("GOOGLE_SPREADSHEET_ID", "Live Google spreadsheet ID", False),
        ("GOOGLE_TEST_SPREADSHEET_ID", "Test-copy spreadsheet ID", False),
    )
    updates: dict[str, str] = {}
    print("Press Return to keep any existing value.\n")
    for key, label, secret in questions:
        updates[key] = _ask(label, current.get(key, ""), secret=secret)
    updates.update(
        {
            "GOOGLE_SERVICE_ACCOUNT_FILE": str(install_dir / "google-service-account.json"),
            "DATA_DIR": str(install_dir / "data"),
            "PARSER_INSTRUCTIONS_FILE": str(
                install_dir / "current" / "config" / "parser-contract.md"
            ),
            "LIVE_MODE": current.get("LIVE_MODE", "false") or "false",
        }
    )
    for key, value in updates.items():
        set_key(env_file, key, value, quote_mode="always")
    env_file.chmod(0o600)
    print(
        "\nConfiguration saved. Keep LIVE_MODE=false. Next run:\n"
        "sudo '/Library/Application Support/SlipbotWagerBot/current/scripts/verify_install.sh'"
    )
