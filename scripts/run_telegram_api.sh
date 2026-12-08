#!/bin/zsh
set -euo pipefail

ENV_FILE="${1:?env file required}"
set -a
source "$ENV_FILE"
set +a

if [[ -x /opt/homebrew/bin/telegram-bot-api ]]; then
  TELEGRAM_BINARY=/opt/homebrew/bin/telegram-bot-api
elif [[ -x /usr/local/bin/telegram-bot-api ]]; then
  TELEGRAM_BINARY=/usr/local/bin/telegram-bot-api
else
  echo "telegram-bot-api is not installed" >&2
  exit 1
fi

DATA_DIR="${DATA_DIR:-/Library/Application Support/SlipbotWagerBot/data}"
mkdir -p "$DATA_DIR/telegram" "$DATA_DIR/telegram-temp"

exec "$TELEGRAM_BINARY" \
  --api-id="$TELEGRAM_API_ID" \
  --api-hash="$TELEGRAM_API_HASH" \
  --local \
  --http-ip-address=127.0.0.1 \
  --http-port=8081 \
  --dir="$DATA_DIR/telegram" \
  --temp-dir="$DATA_DIR/telegram-temp"
