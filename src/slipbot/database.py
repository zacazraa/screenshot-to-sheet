from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .messages import text_pages

# A receipt that cannot be delivered for about two days is dropped.
NOTIFICATION_MAX_ATTEMPTS = 50
# /live and /minus typed before an upload expire if no upload follows.
PENDING_MODE_TTL = timedelta(minutes=30)


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _pending_cutoff() -> str:
    return (datetime.now(UTC) - PENDING_MODE_TTL).isoformat()


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA foreign_keys=ON")
        self._migrate()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                yield self._connection
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise

    def _migrate(self) -> None:
        with self.transaction() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    telegram_user_id INTEGER PRIMARY KEY,
                    role TEXT NOT NULL DEFAULT 'user',
                    approved INTEGER NOT NULL DEFAULT 0,
                    prefix TEXT,
                    skip_prefix INTEGER NOT NULL DEFAULT 0,
                    configured INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS batches (
                    batch_id TEXT PRIMARY KEY,
                    telegram_user_id INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    media_key TEXT,
                    media_paths_json TEXT NOT NULL DEFAULT '[]',
                    is_video INTEGER NOT NULL DEFAULT 0,
                    payload_json TEXT,
                    rows_json TEXT NOT NULL DEFAULT '[]',
                    added INTEGER NOT NULL DEFAULT 0,
                    flagged INTEGER NOT NULL DEFAULT 0,
                    rejected INTEGER NOT NULL DEFAULT 0,
                    graded INTEGER NOT NULL DEFAULT 0,
                    rejection_reasons_json TEXT NOT NULL DEFAULT '[]',
                    error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS fingerprints (
                    fingerprint TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    batch_id TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ai_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT,
                    model TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    cost_micros INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ai_reservations (
                    reservation_id TEXT PRIMARY KEY,
                    batch_id TEXT NOT NULL,
                    estimated_micros INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS video_parse_cache (
                    media_key TEXT NOT NULL,
                    parser_version TEXT NOT NULL,
                    settings_key TEXT NOT NULL,
                    wagers_json TEXT NOT NULL,
                    rejected INTEGER NOT NULL,
                    rejection_reasons_json TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (media_key, parser_version, settings_key)
                );

                CREATE TABLE IF NOT EXISTS notifications (
                    notification_id TEXT PRIMARY KEY, recipient INTEGER NOT NULL,
                    message TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS parse_requests (
                    cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL, expires_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS batches_status_user ON batches(status, telegram_user_id);
                CREATE INDEX IF NOT EXISTS batches_user_created
                    ON batches(telegram_user_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS usage_created ON ai_usage(created_at);
                CREATE INDEX IF NOT EXISTS fingerprints_expiry ON fingerprints(expires_at);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_partners (
                    telegram_user_id INTEGER PRIMARY KEY,
                    partner TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_minus (
                    telegram_user_id INTEGER PRIMARY KEY,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_live_ev (
                    telegram_user_id INTEGER PRIMARY KEY,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_book (
                    telegram_user_id INTEGER PRIMARY KEY,
                    prefix TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_sam (
                    telegram_user_id INTEGER PRIMARY KEY,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_zac (
                    telegram_user_id INTEGER PRIMARY KEY,
                    updated_at TEXT NOT NULL
                );
                """
            )
            notification_columns = {
                str(row["name"]) for row in conn.execute("PRAGMA table_info(notifications)")
            }
            if "attempts" not in notification_columns:
                conn.execute(
                    "ALTER TABLE notifications ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"
                )
            if "next_attempt_at" not in notification_columns:
                conn.execute(
                    "ALTER TABLE notifications ADD COLUMN next_attempt_at TEXT NOT NULL DEFAULT ''"
                )
            batch_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(batches)")}
            if "chat_id" not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN chat_id INTEGER")
            if "parse_audit_json" not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN parse_audit_json TEXT")
            cache_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(video_parse_cache)")
            }
            if "audit_json" not in cache_columns:
                conn.execute("ALTER TABLE video_parse_cache ADD COLUMN audit_json TEXT")
            if "user_snapshot_json" not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN user_snapshot_json TEXT")
            if "partner" not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN partner TEXT")
            if "minus" not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN minus INTEGER NOT NULL DEFAULT 0")
            if "live_ev" not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN live_ev INTEGER NOT NULL DEFAULT 0")
            if "book_prefix" not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN book_prefix TEXT")
            if "target_sheet" not in batch_columns:
                conn.execute(
                    "ALTER TABLE batches ADD COLUMN target_sheet TEXT NOT NULL DEFAULT 'sam'"
                )
            if "rejection_reasons_json" not in batch_columns:
                conn.execute(
                    "ALTER TABLE batches ADD COLUMN rejection_reasons_json "
                    "TEXT NOT NULL DEFAULT '[]'"
                )
            if "graded" not in batch_columns:
                conn.execute("ALTER TABLE batches ADD COLUMN graded INTEGER NOT NULL DEFAULT 0")
            if "duplicates_json" not in batch_columns:
                conn.execute(
                    "ALTER TABLE batches ADD COLUMN duplicates_json TEXT NOT NULL DEFAULT '[]'"
                )

    def ensure_owner_and_admins(self, owner: int, admins: set[int] | frozenset[int]) -> None:
        if owner:
            self.upsert_user(owner, approved=True, role="owner")
        for admin in admins:
            self.upsert_user(admin, approved=True, role="admin")

    def upsert_user(
        self,
        telegram_user_id: int,
        *,
        approved: bool | None = None,
        role: str | None = None,
        prefix: str | None = None,
        skip_prefix: bool | None = None,
        configured: bool | None = None,
    ) -> None:
        current = self.get_user(telegram_user_id) or {}
        values = {
            "role": role if role is not None else current.get("role", "user"),
            "approved": int(approved if approved is not None else current.get("approved", False)),
            "prefix": prefix if prefix is not None else current.get("prefix"),
            "skip_prefix": int(
                skip_prefix if skip_prefix is not None else current.get("skip_prefix", False)
            ),
            "configured": int(
                configured if configured is not None else current.get("configured", False)
            ),
        }
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO users (
                    telegram_user_id, role, approved, prefix, skip_prefix, configured, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    role=excluded.role,
                    approved=excluded.approved,
                    prefix=excluded.prefix,
                    skip_prefix=excluded.skip_prefix,
                    configured=excluded.configured,
                    updated_at=excluded.updated_at
                """,
                (
                    telegram_user_id,
                    values["role"],
                    values["approved"],
                    values["prefix"],
                    values["skip_prefix"],
                    values["configured"],
                    utc_now(),
                ),
            )

    def get_user(self, telegram_user_id: int) -> dict | None:
        row = self._connection.execute(
            "SELECT * FROM users WHERE telegram_user_id=?", (telegram_user_id,)
        ).fetchone()
        return dict(row) if row else None

    def admin_ids(self) -> set[int]:
        rows = self._connection.execute(
            "SELECT telegram_user_id FROM users WHERE approved=1 AND role IN ('owner','admin')"
        ).fetchall()
        return {int(row[0]) for row in rows}

    def create_batch(
        self,
        batch_id: str,
        user_id: int,
        media_key: str,
        media_paths: list[Path],
        is_video: bool,
        *,
        minus: bool = False,
        live_ev: bool = False,
        target_sheet: str = "zac",
        chat_id: int | None = None,
        book_prefix: str | None = None,
    ) -> bool:
        with self.transaction() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO batches (
                    batch_id, telegram_user_id, chat_id, status, media_key, media_paths_json,
                    is_video, minus, live_ev, book_prefix, target_sheet, created_at, updated_at
                ) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    user_id,
                    chat_id,
                    media_key,
                    json.dumps([str(path) for path in media_paths]),
                    int(is_video),
                    int(minus),
                    int(live_ev),
                    book_prefix,
                    target_sheet,
                    utc_now(),
                    utc_now(),
                ),
            )
            if cursor.rowcount == 1:
                user = self.get_user(user_id)
                if user:
                    conn.execute("UPDATE batches SET user_snapshot_json=? WHERE batch_id=?",
                                 (json.dumps(user), batch_id))
            return cursor.rowcount == 1

    def _set_pending_mode(self, table: str, other: str, telegram_user_id: int) -> None:
        with self.transaction() as conn:
            conn.execute(f"DELETE FROM {other} WHERE telegram_user_id=?",  # noqa: S608
                         (telegram_user_id,))
            conn.execute(
                f"""
                INSERT INTO {table} (telegram_user_id, updated_at)
                VALUES (?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    updated_at=excluded.updated_at
                """,  # noqa: S608
                (telegram_user_id, utc_now()),
            )

    def _get_pending_mode(self, table: str, telegram_user_id: int) -> bool:
        row = self._connection.execute(
            f"SELECT 1 FROM {table} WHERE telegram_user_id=? AND updated_at>=?",  # noqa: S608
            (telegram_user_id, _pending_cutoff()),
        ).fetchone()
        return row is not None

    def _assign_pending_mode(
        self, table: str, column: str, telegram_user_id: int, batch_id: str,
    ) -> bool:
        """Atomically attach and consume the user's one-shot mode if it is fresh."""
        with self.transaction() as conn:
            row = conn.execute(
                f"SELECT 1 FROM {table} WHERE telegram_user_id=? AND updated_at>=?",  # noqa: S608
                (telegram_user_id, _pending_cutoff()),
            ).fetchone()
            # An expired mode is dropped so a later upload is an ordinary bet.
            conn.execute(f"DELETE FROM {table} WHERE telegram_user_id=?",  # noqa: S608
                         (telegram_user_id,))
            if not row:
                return False
            conn.execute(
                f"UPDATE batches SET {column}=1, updated_at=? WHERE batch_id=?",  # noqa: S608
                (utc_now(), batch_id),
            )
            return True

    def set_pending_minus(self, telegram_user_id: int) -> None:
        self._set_pending_mode("pending_minus", "pending_live_ev", telegram_user_id)

    def get_pending_minus(self, telegram_user_id: int) -> bool:
        return self._get_pending_mode("pending_minus", telegram_user_id)

    def assign_pending_minus_to_batch(self, telegram_user_id: int, batch_id: str) -> bool:
        return self._assign_pending_mode("pending_minus", "minus", telegram_user_id, batch_id)

    def set_pending_live_ev(self, telegram_user_id: int) -> None:
        self._set_pending_mode("pending_live_ev", "pending_minus", telegram_user_id)

    def get_pending_live_ev(self, telegram_user_id: int) -> bool:
        return self._get_pending_mode("pending_live_ev", telegram_user_id)

    def assign_pending_live_ev_to_batch(self, telegram_user_id: int, batch_id: str) -> bool:
        return self._assign_pending_mode("pending_live_ev", "live_ev", telegram_user_id, batch_id)

    def set_pending_book(self, telegram_user_id: int, prefix: str | None) -> None:
        """The account prefix for the next upload; None clears it."""
        with self.transaction() as conn:
            if prefix is None:
                conn.execute("DELETE FROM pending_book WHERE telegram_user_id=?",
                             (telegram_user_id,))
                return
            conn.execute(
                """
                INSERT INTO pending_book (telegram_user_id, prefix, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    prefix=excluded.prefix, updated_at=excluded.updated_at
                """,
                (telegram_user_id, prefix, utc_now()),
            )

    def get_pending_book(self, telegram_user_id: int) -> str | None:
        row = self._connection.execute(
            "SELECT prefix FROM pending_book WHERE telegram_user_id=? AND updated_at>=?",
            (telegram_user_id, _pending_cutoff()),
        ).fetchone()
        return str(row["prefix"]) if row else None

    def assign_pending_book_to_batch(self, telegram_user_id: int, batch_id: str) -> str | None:
        """Atomically attach and consume the user's account prefix if it is fresh."""
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT prefix FROM pending_book WHERE telegram_user_id=? AND updated_at>=?",
                (telegram_user_id, _pending_cutoff()),
            ).fetchone()
            conn.execute("DELETE FROM pending_book WHERE telegram_user_id=?",
                         (telegram_user_id,))
            if not row:
                return None
            conn.execute("UPDATE batches SET book_prefix=?, updated_at=? WHERE batch_id=?",
                         (row["prefix"], utc_now(), batch_id))
            return str(row["prefix"])

    def clear_pending_modes(self, telegram_user_id: int) -> None:
        """Drop a queued /live or /minus, keeping any account prefix."""
        with self.transaction() as conn:
            for table in ("pending_minus", "pending_live_ev"):
                conn.execute(f"DELETE FROM {table} WHERE telegram_user_id=?",  # noqa: S608
                             (telegram_user_id,))

    def clear_pending_ev(self, telegram_user_id: int) -> None:
        with self.transaction() as conn:
            for table in ("pending_minus", "pending_live_ev", "pending_book"):
                conn.execute(f"DELETE FROM {table} WHERE telegram_user_id=?",  # noqa: S608
                             (telegram_user_id,))

    def update_batch(
        self,
        batch_id: str,
        *,
        status: str,
        rows: list[int] | None = None,
        added: int | None = None,
        flagged: int | None = None,
        rejected: int | None = None,
        graded: int | None = None,
        rejection_reasons: list[str] | None = None,
        error: str | None = None,
        payload: list[dict] | None = None,
        notification_text: str | None = None,
        duplicates: list[str] | None = None,
    ) -> None:
        current = self.get_batch(batch_id)
        if not current:
            raise KeyError(batch_id)
        with self.transaction() as conn:
            conn.execute(
                """
                UPDATE batches SET status=?, rows_json=?, payload_json=?, added=?, flagged=?,
                    rejected=?, graded=?, rejection_reasons_json=?, duplicates_json=?, error=?,
                    updated_at=?
                    WHERE batch_id=?
                """,
                (
                    status,
                    json.dumps(rows if rows is not None else current["rows"]),
                    json.dumps(payload) if payload is not None else current.get("payload_json"),
                    added if added is not None else current["added"],
                    flagged if flagged is not None else current["flagged"],
                    rejected if rejected is not None else current["rejected"],
                    graded if graded is not None else current["graded"],
                    json.dumps(
                        rejection_reasons
                        if rejection_reasons is not None
                        else current["rejection_reasons"]
                    ),
                    json.dumps(duplicates if duplicates is not None else current["duplicates"]),
                    error,
                    utc_now(),
                    batch_id,
                ),
            )
            if notification_text is not None:
                # Receipts go where the upload came from (a group or the DM).
                recipients = self.admin_ids() | {
                    current.get("chat_id") or current["telegram_user_id"]
                }
                conn.executemany(
                    "INSERT OR IGNORE INTO notifications "
                    "(notification_id, recipient, message, created_at) VALUES (?, ?, ?, ?)",
                    [(f"{batch_id}:{recipient}:{index}", recipient, page, utc_now())
                     for recipient in recipients
                     for index, page in enumerate(text_pages(notification_text))],
                )

    def get_batch(self, batch_id: str) -> dict | None:
        row = self._connection.execute(
            "SELECT * FROM batches WHERE batch_id=?", (batch_id,)
        ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["parse_audit"] = json.loads(result.get("parse_audit_json") or "{}")
        result["user_snapshot"] = json.loads(result.get("user_snapshot_json") or "null")
        result["rows"] = json.loads(result.pop("rows_json"))
        result["media_paths"] = json.loads(result.pop("media_paths_json"))
        result["rejection_reasons"] = json.loads(result.pop("rejection_reasons_json"))
        result["duplicates"] = json.loads(result.pop("duplicates_json", None) or "[]")
        result["payload"] = (
            json.loads(result["payload_json"]) if result.get("payload_json") else None
        )
        return result

    def recoverable_batches(self) -> list[dict]:
        rows = self._connection.execute(
            """
            SELECT batch_id FROM batches
            WHERE status IN (
                'queued', 'processing', 'parsed', 'delivery', 'writing', 'unknown_write_outcome',
                'budget_hold'
            )
            ORDER BY created_at
            """
        ).fetchall()
        return [self.get_batch(str(row[0])) for row in rows]

    def active_batch_count(self, telegram_user_id: int) -> int:
        row = self._connection.execute(
            """
            SELECT COUNT(*) FROM batches
             WHERE telegram_user_id=?
               AND status IN (
                   'queued', 'processing', 'parsed', 'delivery', 'writing',
                   'unknown_write_outcome', 'budget_hold'
               )
            """,
            (telegram_user_id,),
        ).fetchone()
        return int(row[0])

    def batch_status_counts(self) -> dict[str, int]:
        rows = self._connection.execute(
            "SELECT status, COUNT(*) AS count FROM batches GROUP BY status"
        ).fetchall()
        return {str(row["status"]): int(row["count"]) for row in rows}

    def stale_active_batch_count(self, older_than_minutes: int = 30) -> int:
        cutoff = (datetime.now(UTC) - timedelta(minutes=older_than_minutes)).isoformat()
        row = self._connection.execute(
            """
            SELECT COUNT(*) FROM batches
             WHERE status IN ('queued', 'processing', 'parsed', 'delivery', 'writing')
               AND updated_at<?
            """,
            (cutoff,),
        ).fetchone()
        return int(row[0])

    def stale_ai_reservation_count(self, older_than_minutes: int = 15) -> int:
        cutoff = (datetime.now(UTC) - timedelta(minutes=older_than_minutes)).isoformat()
        row = self._connection.execute(
            "SELECT COUNT(*) FROM ai_reservations WHERE created_at<?", (cutoff,)
        ).fetchone()
        return int(row[0])

    def enqueue_notification(self, notification_id, recipient, message):
        with self.transaction() as conn:
            conn.executemany("INSERT OR IGNORE INTO notifications "
                             "(notification_id, recipient, message, created_at) "
                             "VALUES (?, ?, ?, ?)",
                             [(f"{notification_id}:{index}", recipient, page, utc_now())
                              for index, page in enumerate(text_pages(message))])

    def recent_batches(self, user_id: int, *, limit: int = 10) -> list[dict]:
        rows = self._connection.execute(
            "SELECT batch_id, status, target_sheet, added, rejected FROM batches "
            "WHERE telegram_user_id=? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def pending_notifications(self):
        # Messages that keep failing back off, so they never starve newer receipts.
        return [dict(row) for row in self._connection.execute(
            "SELECT * FROM notifications WHERE next_attempt_at<=? "
            "ORDER BY created_at, notification_id LIMIT 100", (utc_now(),),
        ).fetchall()]

    def failed_notification(self, notification_id: str) -> None:
        with self.transaction() as conn:
            row = conn.execute("SELECT attempts FROM notifications WHERE notification_id=?",
                               (notification_id,)).fetchone()
            if not row:
                return
            attempts = int(row[0]) + 1
            if attempts >= NOTIFICATION_MAX_ATTEMPTS:
                conn.execute("DELETE FROM notifications WHERE notification_id=?",
                             (notification_id,))
                return
            delay = timedelta(minutes=min(2 ** attempts, 60))
            conn.execute(
                "UPDATE notifications SET attempts=?, next_attempt_at=? WHERE notification_id=?",
                (attempts, (datetime.now(UTC) + delay).isoformat(), notification_id),
            )

    def delivered_notification(self, notification_id):
        with self.transaction() as conn:
            conn.execute("DELETE FROM notifications WHERE notification_id=?", (notification_id,))

    def planned_wagers(self, target_sheet: str) -> list[tuple[int, dict]]:
        """Row/payload pairs of writes whose outcome is not yet confirmed."""
        records = self._connection.execute(
            "SELECT rows_json, payload_json FROM batches WHERE target_sheet=? AND status IN "
            "('writing', 'unknown_write_outcome')", (target_sheet,),
        ).fetchall()
        return [
            (int(row), payload)
            for record in records if record["payload_json"]
            for row, payload in zip(
                json.loads(record["rows_json"]), json.loads(record["payload_json"]), strict=False
            )
        ]

    def reserved_rows(self, target_sheet: str) -> set[int]:
        records = self._connection.execute(
            "SELECT rows_json FROM batches WHERE target_sheet=? AND status IN "
            "('writing', 'unknown_write_outcome', 'delivery_conflict')", (target_sheet,),
        ).fetchall()
        return {int(row) for record in records for row in json.loads(record[0])}

    def record_usage(
        self,
        batch_id: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cost_micros: int,
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_usage (
                    batch_id, model, input_tokens, output_tokens, cost_micros, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (batch_id, model, input_tokens, output_tokens, cost_micros, utc_now()),
            )

    def reserve_ai_budget(
        self,
        reservation_id: str,
        batch_id: str,
        estimated_micros: int,
        limit_micros: int,
    ) -> bool:
        now = datetime.now(UTC)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        with self.transaction() as conn:
            used = int(
                conn.execute(
                    "SELECT COALESCE(SUM(cost_micros), 0) FROM ai_usage WHERE created_at>=?",
                    (month_start,),
                ).fetchone()[0]
            )
            reserved = int(
                conn.execute(
                    "SELECT COALESCE(SUM(estimated_micros), 0) FROM ai_reservations"
                ).fetchone()[0]
            )
            if used + reserved + estimated_micros > limit_micros:
                return False
            conn.execute(
                """
                INSERT INTO ai_reservations (
                    reservation_id, batch_id, estimated_micros, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (reservation_id, batch_id, estimated_micros, utc_now()),
            )
            return True

    def release_ai_reservation(self, reservation_id: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "DELETE FROM ai_reservations WHERE reservation_id=?", (reservation_id,)
            )

    def settle_ai_reservation(self, reservation_id, batch_id, model, inputs, outputs, cost):
        with self.transaction() as conn:
            if not conn.execute("SELECT 1 FROM ai_reservations WHERE reservation_id=?",
                                (reservation_id,)).fetchone():
                return
            conn.execute("INSERT INTO ai_usage (batch_id, model, input_tokens, output_tokens, "
                         "cost_micros, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                         (batch_id, model, inputs, outputs, cost, utc_now()))
            conn.execute("DELETE FROM ai_reservations WHERE reservation_id=?", (reservation_id,))

    def recover_ai_reservations(self):
        # Called only at startup while the process owns the runtime lock.
        rows = self._connection.execute("SELECT * FROM ai_reservations").fetchall()
        for row in rows:
            self.settle_ai_reservation(row["reservation_id"], row["batch_id"],
                                       "unknown-interrupted-request", 0, 0,
                                       row["estimated_micros"])

    def get_parse_request(self, key):
        row = self._connection.execute(
            "SELECT payload FROM parse_requests WHERE cache_key=? AND expires_at>?",
            (key, utc_now()),
        ).fetchone()
        return json.loads(row[0]) if row else None

    def put_parse_request(self, key, payload, days=7):
        with self.transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO parse_requests VALUES (?, ?, ?)",
                         (key, json.dumps(payload),
                          (datetime.now(UTC) + timedelta(days=days)).isoformat()))

    def get_video_parse_cache(
        self, media_key: str, parser_version: str, settings_key: str
    ) -> dict | None:
        row = self._connection.execute(
            """
            SELECT wagers_json, rejected, rejection_reasons_json, audit_json
              FROM video_parse_cache
             WHERE media_key=? AND parser_version=? AND settings_key=?
               AND expires_at>?
            """,
            (media_key, parser_version, settings_key, utc_now()),
        ).fetchone()
        if not row:
            return None
        return {
            "wagers": json.loads(row["wagers_json"]),
            "rejected": int(row["rejected"]),
            "rejection_reasons": json.loads(row["rejection_reasons_json"]),
            "audit": json.loads(row["audit_json"] or "{}"),
        }

    def put_video_parse_cache(
        self,
        media_key: str,
        parser_version: str,
        settings_key: str,
        wagers: list[dict],
        rejected: int,
        rejection_reasons: list[str],
        days: int,
        audit: dict | None = None,
    ) -> None:
        expires = (datetime.now(UTC) + timedelta(days=days)).isoformat()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO video_parse_cache (
                    media_key, parser_version, settings_key, wagers_json,
                    rejected, rejection_reasons_json, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(media_key, parser_version, settings_key) DO UPDATE SET
                    wagers_json=excluded.wagers_json,
                    rejected=excluded.rejected,
                    rejection_reasons_json=excluded.rejection_reasons_json,
                    expires_at=excluded.expires_at,
                    created_at=excluded.created_at
                """,
                (
                    media_key,
                    parser_version,
                    settings_key,
                    json.dumps(wagers),
                    rejected,
                    json.dumps(rejection_reasons),
                    expires,
                    utc_now(),
                ),
            )
            conn.execute("UPDATE video_parse_cache SET audit_json=? WHERE media_key=? "
                         "AND parser_version=? AND settings_key=?",
                         (json.dumps(audit or {}), media_key, parser_version, settings_key))


    def save_parse_audit(self, batch_id, audit):
        with self.transaction() as conn:
            conn.execute("UPDATE batches SET parse_audit_json=? WHERE batch_id=?",
                         (json.dumps(audit), batch_id))

    def monthly_cost_micros(self, now: datetime | None = None) -> int:
        now = now or datetime.now(UTC)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        row = self._connection.execute(
            "SELECT COALESCE(SUM(cost_micros), 0) FROM ai_usage WHERE created_at>=?",
            (month_start,),
        ).fetchone()
        return int(row[0])

    def set_setting(self, key: str, value: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, value, utc_now()),
            )

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self._connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else default

    def cleanup(self, retention_days: int) -> None:
        cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).isoformat()
        with self.transaction() as conn:
            conn.execute("DELETE FROM fingerprints")  # Legacy duplicate keys.
            conn.execute("DELETE FROM video_parse_cache WHERE expires_at<=?", (utc_now(),))
            conn.execute("DELETE FROM parse_requests WHERE expires_at<=?", (utc_now(),))
            conn.execute(
                """
                UPDATE batches
                SET media_key=NULL, media_paths_json='[]', payload_json=NULL, parse_audit_json=NULL
                WHERE created_at<? AND status IN ('complete','rejected','failed')
                """,
                (cutoff,),
            )

    def backup_daily(
        self,
        backup_dir: Path,
        *,
        retention_days: int = 14,
        now: datetime | None = None,
    ) -> Path:
        """Create one consistent online SQLite backup per UTC day."""
        now = now or datetime.now(UTC)
        backup_dir.mkdir(parents=True, exist_ok=True)
        destination = backup_dir / f"slipbot-{now:%Y-%m-%d}.sqlite3"
        with self._lock:
            if not destination.exists():
                temporary = destination.with_suffix(".tmp")
                # Background backup uses its own connection; application reads and
                # transactions must not share a connection across worker threads.
                source = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
                backup = sqlite3.connect(temporary)
                try:
                    source.backup(backup)
                    if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise sqlite3.DatabaseError("Backup integrity check failed")
                    backup.close()
                    temporary.replace(destination)
                finally:
                    backup.close()
                    source.close()
                    temporary.unlink(missing_ok=True)
        cutoff = now - timedelta(days=retention_days)
        for candidate in backup_dir.glob("slipbot-????-??-??.sqlite3"):
            try:
                backup_date = datetime.strptime(candidate.stem.removeprefix("slipbot-"), "%Y-%m-%d")
                backup_date = backup_date.replace(tzinfo=UTC)
            except ValueError:
                continue
            if backup_date < cutoff:
                candidate.unlink()
        return destination

    def close(self) -> None:
        self._connection.close()
