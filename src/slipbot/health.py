from __future__ import annotations

import argparse
import contextlib
import json
import shutil
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

SERVICE_LABELS = ("com.slipbot.wager-bot", "com.slipbot.telegram-bot-api")
ACTIVE_BATCH_STATUSES = ("queued", "processing", "parsed", "delivery", "writing")


def database_health(
    database_path: Path,
    *,
    stale_after: timedelta = timedelta(minutes=30),
    now: datetime | None = None,
) -> dict:
    now = now or datetime.now(UTC)
    result = {
        "database": "missing",
        "last_complete": None,
        "stale_batches": [],
        "budget_holds": [],
        "blocked_deliveries": [],
        "stale_reservations": 0,
        "monthly_cost_usd": 0.0,
        "worker_heartbeat": None,
    }
    if not database_path.is_file():
        return result
    connection = sqlite3.connect(f"file:{database_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        integrity = connection.execute("PRAGMA quick_check").fetchone()[0]
        result["database"] = str(integrity)
        complete = connection.execute(
            "SELECT batch_id, updated_at FROM batches WHERE status='complete' "
            "ORDER BY updated_at DESC LIMIT 1"
        ).fetchone()
        if complete:
            result["last_complete"] = dict(complete)
        placeholders = ",".join("?" for _ in ACTIVE_BATCH_STATUSES)
        cutoff = (now - stale_after).isoformat()
        stale = connection.execute(
            f"SELECT batch_id, status, updated_at FROM batches "  # noqa: S608
            f"WHERE status IN ({placeholders}) AND updated_at<? ORDER BY updated_at",
            (*ACTIVE_BATCH_STATUSES, cutoff),
        ).fetchall()
        result["stale_batches"] = [dict(row) for row in stale]
        held = connection.execute(
            "SELECT batch_id, updated_at FROM batches WHERE status='budget_hold' "
            "ORDER BY updated_at"
        ).fetchall()
        result["budget_holds"] = [dict(row) for row in held]
        result["blocked_deliveries"] = [dict(row) for row in connection.execute(
            "SELECT batch_id, status, updated_at FROM batches "
            "WHERE status IN ('unknown_write_outcome', 'delivery_conflict') ORDER BY updated_at"
        )]
        result["stale_reservations"] = connection.execute(
            "SELECT COUNT(*) FROM ai_reservations WHERE created_at<?",
            ((now - timedelta(minutes=15)).isoformat(),),
        ).fetchone()[0]
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        micros = connection.execute(
            "SELECT COALESCE(SUM(cost_micros),0) FROM ai_usage WHERE created_at>=?",
            (month_start,),
        ).fetchone()[0]
        result["monthly_cost_usd"] = int(micros) / 1_000_000
        beat = connection.execute(
            "SELECT value FROM settings WHERE key='worker_heartbeat'"
        ).fetchone()
        if beat:
            with contextlib.suppress(TypeError, ValueError):
                result["worker_heartbeat"] = float(beat[0])
    finally:
        connection.close()
    return result


def database_failures(report: dict) -> list[str]:
    """Problems that mean the bot itself is broken (these gate a deploy)."""
    if report["database"] != "ok":
        return [f"database: {report['database']}"]
    return []


def heartbeat_failures(
    report: dict, *, now: float, since: float | None = None, max_age: float = 180,
) -> list[str]:
    """The worker writes a heartbeat every minute; a missing or old one means it is stuck."""
    beat = report.get("worker_heartbeat")
    if beat is None:
        return ["worker heartbeat missing"]
    if since is not None and beat < since:
        return ["worker has not started since the restart"]
    if now - beat > max_age:
        return [f"worker heartbeat is {int(now - beat)}s old"]
    return []


def attention_items(report: dict) -> list[str]:
    """Saved work that needs a look. Reported, but never blocks a deploy:
    a release that fixes the cause must still be able to go out."""
    items = []
    for status, label in (
        ("unknown_write_outcome", "unknown Google Sheets write outcome"),
        ("delivery_conflict", "Google Sheets delivery conflict"),
    ):
        count = sum(row["status"] == status for row in report["blocked_deliveries"])
        if count:
            items.append(f"{count} {label}{'s' if count != 1 else ''}")
    if report["stale_batches"]:
        items.append(f"{len(report['stale_batches'])} active batch(es) older than 30 minutes")
    if report["budget_holds"]:
        items.append(f"{len(report['budget_holds'])} budget-held batch(es)")
    if report["stale_reservations"]:
        items.append(f"{report['stale_reservations']} AI reservation(s) older than 15 minutes")
    return items


def service_is_running(label: str) -> bool:
    completed = subprocess.run(
        ["launchctl", "print", f"system/{label}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode == 0 and "state = running" in completed.stdout


def local_telegram_api_responds(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3):
            return True
    except urllib.error.HTTPError:
        # The root endpoint normally returns 404; receiving it proves the local
        # server accepted and answered the connection.
        return True
    except (OSError, urllib.error.URLError):
        return False


def build_report(
    database_path: Path,
    install_dir: Path,
    log_dir: Path,
    telegram_api_url: str,
) -> tuple[dict, bool]:
    database = database_health(database_path)
    services = {label: service_is_running(label) for label in SERVICE_LABELS}
    disk = shutil.disk_usage(install_dir)
    error_log = log_dir / "wager-bot-error.log"
    report = {
        "ready": True,
        "services": services,
        "local_telegram_api": local_telegram_api_responds(telegram_api_url),
        **database,
        "disk_free_gb": round(disk.free / (1024**3), 2),
        "error_log_mb": round(error_log.stat().st_size / (1024**2), 2)
        if error_log.is_file()
        else 0.0,
    }
    report["attention"] = attention_items(database)
    ready = (
        all(services.values())
        and report["local_telegram_api"]
        and not database_failures(database)
        and not heartbeat_failures(database, now=datetime.now(UTC).timestamp())
        and report["disk_free_gb"] >= 2
    )
    report["ready"] = ready
    return report, ready


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only Slipbot production health check")
    parser.add_argument(
        "--install-dir", type=Path, default=Path("/Library/Application Support/SlipbotWagerBot")
    )
    parser.add_argument("--log-dir", type=Path, default=Path("/Library/Logs/SlipbotWagerBot"))
    parser.add_argument("--telegram-api-url", default="http://127.0.0.1:8081/")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    report, ready = build_report(
        args.install_dir / "data" / "slipbot.sqlite3",
        args.install_dir,
        args.log_dir,
        args.telegram_api_url,
    )
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print("Slipbot is READY" if ready else "Slipbot is NOT RUNNING CORRECTLY")
        for item in report["attention"]:
            print(f"! needs a look: {item}")
        beat = report["worker_heartbeat"]
        age = datetime.now(UTC).timestamp() - beat if beat else None
        print("- worker heartbeat: " + (f"{int(age)}s ago" if age is not None else "missing"))
        for label, running in report["services"].items():
            print(f"- {label}: {'running' if running else 'not running'}")
        print(
            "- local Telegram API: "
            + ("responding" if report["local_telegram_api"] else "not responding")
        )
        print(f"- database: {report['database']}")
        print(f"- stale batches: {len(report['stale_batches'])}")
        print(f"- budget-held batches: {len(report['budget_holds'])}")
        print(f"- blocked deliveries: {len(report['blocked_deliveries'])}")
        print(f"- stale AI reservations: {report['stale_reservations']}")
        print(f"- AI cost this month: ${report['monthly_cost_usd']:.4f}")
        print(f"- disk free: {report['disk_free_gb']:.2f} GB")
        print(f"- error log: {report['error_log_mb']:.2f} MB")
    sys.exit(0 if ready else 1)


if __name__ == "__main__":
    main()
