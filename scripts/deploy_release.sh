#!/bin/zsh
set -euo pipefail
trap 'echo "release_failed_line=$LINENO" >&2' ERR

if [[ "$EUID" -ne 0 ]]; then
  echo "Run with sudo." >&2
  exit 1
fi

source_dir="${1:-$(cd "$(dirname "$0")/.." && pwd)}"
install_dir="/Library/Application Support/SlipbotWagerBot"
releases_dir="$install_dir/releases"
release_id="$(date +%Y%m%d-%H%M%S)-$(git -C "$source_dir" rev-parse --short HEAD 2>/dev/null || echo local)"
release_dir="$releases_dir/$release_id"
previous_target=""

if [[ -L "$install_dir/current" ]]; then
  previous_target="$(readlink "$install_dir/current")"
fi

mkdir -p "$release_dir"
for item in src config scripts tests pyproject.toml README.md; do
  ditto "$source_dir/$item" "$release_dir/$item"
done

python_bin="$(command -v python3.12)"
"$python_bin" -m venv "$release_dir/.venv"
"$release_dir/.venv/bin/python" -m pip install --quiet --upgrade pip
"$release_dir/.venv/bin/python" -m pip install --quiet "${release_dir}[dev]"
PYTHONPATH="$release_dir/src" \
  "$release_dir/.venv/bin/python" -m pytest "$release_dir/tests" -q \
    --basetemp "$release_dir/.pytest-tmp"
"$release_dir/.venv/bin/ruff" check "$release_dir/src" "$release_dir/scripts" "$release_dir/tests"

chown -R _slipbotwager:staff "$release_dir"
chmod -R o-rwx "$release_dir"
ln -sfn "$release_dir" "$install_dir/current.next"
mv -h "$install_dir/current.next" "$install_dir/current"

if [[ "${SLIPBOT_SKIP_RESTART:-false}" == "true" ]]; then
  echo "release=$release_id status=staged"
  exit 0
fi

restart_time="$(date +%s)"
if ! launchctl kickstart -k system/com.slipbot.wager-bot; then
  if [[ -n "$previous_target" ]]; then
    ln -sfn "$previous_target" "$install_dir/current.rollback"
    mv -h "$install_dir/current.rollback" "$install_dir/current"
    launchctl kickstart -k system/com.slipbot.wager-bot || true
  fi
  echo "Release failed to start and was rolled back." >&2
  exit 1
fi

# The new worker must check in after the restart, not just the old heartbeat.
healthy=false
for attempt in {1..20}; do
  sleep 3
  if launchctl print system/com.slipbot.wager-bot >/dev/null 2>&1 && \
    sudo -u _slipbotwager \
      "$install_dir/current/.venv/bin/slipbot-healthcheck" \
      --env-file "$install_dir/.env" --since "$restart_time"; then
    healthy=true
    break
  fi
done
if [[ "$healthy" != "true" ]]; then
  if [[ -n "$previous_target" ]]; then
    ln -sfn "$previous_target" "$install_dir/current.rollback"
    mv -h "$install_dir/current.rollback" "$install_dir/current"
    launchctl kickstart -k system/com.slipbot.wager-bot || true
  fi
  echo "Release failed health check and was rolled back." >&2
  exit 1
fi

echo "release=$release_id status=healthy"
