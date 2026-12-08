#!/bin/zsh
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this reset with sudo." >&2
  exit 1
fi

install_dir="/Library/Application Support/SlipbotWagerBot"
database="$install_dir/data/slipbot.sqlite3"
backup_dir="/Library/Application Support/SlipbotWagerBot Backups/$(date +%Y%m%d-%H%M%S)-fresh-start"
plist="/Library/LaunchDaemons/com.slipbot.wager-bot.plist"

mkdir -p "$backup_dir"
launchctl bootout system/com.slipbot.wager-bot 2>/dev/null || true
trap 'launchctl bootstrap system "$plist" 2>/dev/null || true' EXIT

"$install_dir/current/.venv/bin/python" - "$database" "$backup_dir/slipbot.sqlite3" <<'PY'
import sqlite3
import sys

source = sqlite3.connect(sys.argv[1])
backup = sqlite3.connect(sys.argv[2])
try:
    source.backup(backup)
finally:
    backup.close()

try:
    with source:
        for table in (
            "fingerprints",
            "video_parse_cache",
            "pending_partners",
            "pending_minus",
            "pending_live_ev",
            "pending_zac",
            "batches",
        ):
            exists = source.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if exists:
                source.execute(f"DELETE FROM {table}")
finally:
    source.close()
PY

launchctl bootstrap system "$plist"
trap - EXIT
echo "reset=ok backup=$backup_dir"
