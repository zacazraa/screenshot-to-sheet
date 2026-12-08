import sqlite3
from pathlib import Path

from slipbot.database import Database

install_dir = Path("/Library/Application Support/SlipbotWagerBot")
live_database_path = install_dir / "data/slipbot.sqlite3"
test_database_path = install_dir / "data-test/slipbot.sqlite3"

test_database = Database(test_database_path)
test_database.close()

if live_database_path.is_file():
    database = sqlite3.connect(test_database_path)
    database.execute("ATTACH DATABASE ? AS live", (str(live_database_path),))
    database.execute(
        """
        INSERT OR REPLACE INTO users (
            telegram_user_id, role, approved, prefix, skip_prefix, configured, updated_at
        )
        SELECT telegram_user_id, role, approved, prefix, skip_prefix, configured, updated_at
          FROM live.users
        """
    )
    database.commit()
    database.close()

print("test_database=ready")
