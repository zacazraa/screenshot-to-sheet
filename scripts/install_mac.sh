#!/bin/zsh
set -euo pipefail
trap 'echo "install_failed_line=$LINENO" >&2' ERR

if [[ "$EUID" -ne 0 ]]; then
  echo "Run this installer with sudo." >&2
  exit 1
fi

SOURCE_DIR="$(cd "$(dirname "$0")/.." && pwd)"
INSTALL_DIR="/Library/Application Support/SlipbotWagerBot"
LOG_DIR="/Library/Logs/SlipbotWagerBot"
BACKUP_DIR="/Library/Application Support/SlipbotWagerBot Backups"
SERVICE_USER="_slipbotwager"
TELEGRAM_BOT_API_COMMIT="adfd7f6a8e990272851777eeb3ae0def4216f161"

if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  next_uid="$(dscl . -list /Users UniqueID | awk '$2 >= 500 && $2 < 600 {print $2}' | sort -n | tail -1)"
  next_uid="$(( ${next_uid:-499} + 1 ))"
  dscl . -create "/Users/$SERVICE_USER"
  dscl . -create "/Users/$SERVICE_USER" UserShell /usr/bin/false
  dscl . -create "/Users/$SERVICE_USER" RealName "Screenshot to Sheet"
  dscl . -create "/Users/$SERVICE_USER" UniqueID "$next_uid"
  dscl . -create "/Users/$SERVICE_USER" PrimaryGroupID 20
  dscl . -create "/Users/$SERVICE_USER" NFSHomeDirectory "$INSTALL_DIR"
fi

if [[ ! -x /opt/homebrew/bin/brew && ! -x /usr/local/bin/brew ]]; then
  echo "Homebrew is required. Install it from https://brew.sh, then rerun." >&2
  exit 1
fi

if [[ -x /opt/homebrew/bin/brew ]]; then
  BREW=/opt/homebrew/bin/brew
else
  BREW=/usr/local/bin/brew
fi
BREW_PREFIX="$("$BREW" --prefix)"

CONSOLE_USER="${SUDO_USER:-$(stat -f '%Su' /dev/console)}"
sudo -u "$CONSOLE_USER" env HOMEBREW_NO_AUTO_UPDATE=1 \
  "$BREW" install python@3.12 cmake gperf openssl@3

TELEGRAM_BINARY="/usr/local/bin/telegram-bot-api"
if [[ ! -x "$TELEGRAM_BINARY" && ! -x /opt/homebrew/bin/telegram-bot-api ]]; then
  BUILD_DIR="$(mktemp -d /tmp/slipbot-telegram-bot-api.XXXXXX)"
  trap 'rm -rf "$BUILD_DIR"' EXIT
  chown "$CONSOLE_USER" "$BUILD_DIR"

  sudo -u "$CONSOLE_USER" git clone --depth 1 --recursive \
    https://github.com/tdlib/telegram-bot-api.git "$BUILD_DIR/source"
  sudo -u "$CONSOLE_USER" git -C "$BUILD_DIR/source" fetch --depth 1 origin \
    "$TELEGRAM_BOT_API_COMMIT"
  sudo -u "$CONSOLE_USER" git -C "$BUILD_DIR/source" checkout --detach \
    "$TELEGRAM_BOT_API_COMMIT"
  sudo -u "$CONSOLE_USER" git -C "$BUILD_DIR/source" submodule update --init --recursive
  mkdir "$BUILD_DIR/build"
  chown "$CONSOLE_USER" "$BUILD_DIR/build"
  sudo -u "$CONSOLE_USER" "$BREW_PREFIX/bin/cmake" \
    -S "$BUILD_DIR/source" \
    -B "$BUILD_DIR/build" \
    -DCMAKE_BUILD_TYPE=Release \
    -DOPENSSL_ROOT_DIR="$("$BREW" --prefix openssl@3)"
  sudo -u "$CONSOLE_USER" "$BREW_PREFIX/bin/cmake" \
    --build "$BUILD_DIR/build" \
    --target telegram-bot-api \
    --parallel "$(sysctl -n hw.logicalcpu)"
  install -m 755 "$BUILD_DIR/build/telegram-bot-api" "$TELEGRAM_BINARY"
fi

mkdir -p "$INSTALL_DIR/releases" "$INSTALL_DIR/data" "$LOG_DIR" "$BACKUP_DIR"

if [[ ! -f "$INSTALL_DIR/.env" ]]; then
  cp "$SOURCE_DIR/.env.example" "$INSTALL_DIR/.env"
  chmod 600 "$INSTALL_DIR/.env"
fi
chown -R "$SERVICE_USER":staff "$INSTALL_DIR" "$LOG_DIR"
chmod 750 "$INSTALL_DIR" "$INSTALL_DIR/data" "$LOG_DIR"
chmod 600 "$INSTALL_DIR/.env"

SLIPBOT_SKIP_RESTART=true "$SOURCE_DIR/scripts/deploy_release.sh" "$SOURCE_DIR"

sed \
  -e "s|__INSTALL_DIR__|$INSTALL_DIR|g" \
  -e "s|__LOG_DIR__|$LOG_DIR|g" \
  "$SOURCE_DIR/deploy/com.slipbot.wager-bot.plist.template" \
  > /Library/LaunchDaemons/com.slipbot.wager-bot.plist

sed \
  -e "s|__INSTALL_DIR__|$INSTALL_DIR|g" \
  -e "s|__LOG_DIR__|$LOG_DIR|g" \
  "$SOURCE_DIR/deploy/com.slipbot.telegram-bot-api.plist.template" \
  > /Library/LaunchDaemons/com.slipbot.telegram-bot-api.plist

chmod 644 /Library/LaunchDaemons/com.slipbot.*.plist
chmod 755 "$INSTALL_DIR/current/scripts/run_telegram_api.sh"
plutil -lint /Library/LaunchDaemons/com.slipbot.wager-bot.plist
plutil -lint /Library/LaunchDaemons/com.slipbot.telegram-bot-api.plist

launchctl bootout system/com.slipbot.wager-bot 2>/dev/null || true
launchctl bootout system/com.slipbot.telegram-bot-api 2>/dev/null || true

echo
echo "Installation files are ready."
echo "Next: add google-service-account.json, then run:"
echo "sudo -u $SERVICE_USER \"$INSTALL_DIR/current/.venv/bin/slipbot-configure\""
echo "Services were not started because credentials must be configured first."
