from __future__ import annotations

import argparse
import json
import shutil
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .config import Settings
from .database import Database
from .health import attention_items, database_failures, database_health, heartbeat_failures


@dataclass(frozen=True)
class HealthReport:
    failures: list[str]
    attention: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures


class HealthChecker:
    """Production readiness behind one small, deterministic interface."""

    def __init__(
        self,
        database: Database,
        *,
        telegram_probe: Callable[[], bool],
        free_bytes: Callable[[], int],
        minimum_free_bytes: int = 2 * 1024**3,
    ) -> None:
        self.database = database
        self.telegram_probe = telegram_probe
        self.free_bytes = free_bytes
        self.minimum_free_bytes = minimum_free_bytes

    def check(self, *, since: float | None = None, now: float | None = None) -> HealthReport:
        failures: list[str] = []
        if not self.telegram_probe():
            failures.append("Telegram Bot API probe failed")
        available = self.free_bytes()
        if available < self.minimum_free_bytes:
            failures.append(
                f"free disk below {self.minimum_free_bytes // 1024**3} GiB"
            )
        report = database_health(self.database.path)
        failures.extend(database_failures(report))
        failures.extend(heartbeat_failures(report, now=now or time.time(), since=since))
        return HealthReport(failures, attention_items(report))


def _telegram_probe(settings: Settings) -> bool:
    url = f"{settings.telegram_bot_api_url}/bot{settings.telegram_bot_token}/getMe"
    try:
        with urllib.request.urlopen(url, timeout=10) as response:  # noqa: S310
            payload = json.load(response)
    except Exception:
        return False
    return bool(payload.get("ok"))


def main() -> None:
    argument_parser = argparse.ArgumentParser()
    argument_parser.add_argument("--env-file", type=Path, required=True)
    argument_parser.add_argument(
        "--since", type=float, default=None,
        help="Unix time of the restart; the worker must have checked in after it.",
    )
    args = argument_parser.parse_args()
    settings = Settings.load(args.env_file)
    settings.validate_runtime()
    database = Database(settings.data_dir / "slipbot.sqlite3")
    try:
        checker = HealthChecker(
            database,
            telegram_probe=lambda: _telegram_probe(settings),
            free_bytes=lambda: shutil.disk_usage(settings.data_dir).free,
        )
        report = checker.check(since=args.since)
    finally:
        database.close()
    if not report.ok:
        raise SystemExit("healthcheck=failed: " + "; ".join(report.failures))
    for item in report.attention:
        print(f"attention: {item}")
    print("healthcheck=ok")


if __name__ == "__main__":
    main()
