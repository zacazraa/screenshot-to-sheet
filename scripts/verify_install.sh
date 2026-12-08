#!/bin/zsh
set -euo pipefail

INSTALL_DIR="/Library/Application Support/SlipbotWagerBot"
ENV_FILE="$INSTALL_DIR/.env"

test -f "$ENV_FILE"
test -f "$INSTALL_DIR/google-service-account.json"
test "$(stat -f '%Su' "$ENV_FILE")" = "_slipbotwager"
test "$(stat -f '%Su' "$INSTALL_DIR/google-service-account.json")" = "_slipbotwager"
test -x /usr/local/bin/telegram-bot-api -o -x /opt/homebrew/bin/telegram-bot-api
"$INSTALL_DIR/current/.venv/bin/python" -m pytest \
  "$INSTALL_DIR/current/tests" -q
"$INSTALL_DIR/current/.venv/bin/ruff" check \
  "$INSTALL_DIR/current/src" "$INSTALL_DIR/current/scripts" "$INSTALL_DIR/current/tests"
sudo -u _slipbotwager "$INSTALL_DIR/current/.venv/bin/slipbot-healthcheck" \
  --env-file "$ENV_FILE"
plutil -lint /Library/LaunchDaemons/com.slipbot.wager-bot.plist
plutil -lint /Library/LaunchDaemons/com.slipbot.telegram-bot-api.plist

echo "Local installation checks passed."
