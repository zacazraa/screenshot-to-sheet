#!/bin/zsh
set -euo pipefail

source_dir="${1:?source checkout required}"
install_dir="/Library/Application Support/SlipbotWagerBot"
backup_dir="/Library/Application Support/SlipbotWagerBot Backups/$(date +%Y%m%d-%H%M%S)-activation"
wager_plist="/Library/LaunchDaemons/com.slipbot.wager-bot.plist"
telegram_plist="/Library/LaunchDaemons/com.slipbot.telegram-bot-api.plist"

mkdir -p "$backup_dir"
cp -p "$wager_plist" "$backup_dir/com.slipbot.wager-bot.plist"
cp -p "$telegram_plist" "$backup_dir/com.slipbot.telegram-bot-api.plist"

rollback() {
  echo "activation=rollback" >&2
  launchctl bootout system/com.slipbot.wager-bot 2>/dev/null || true
  launchctl bootout system/com.slipbot.telegram-bot-api 2>/dev/null || true
  cp -p "$backup_dir/com.slipbot.wager-bot.plist" "$wager_plist"
  cp -p "$backup_dir/com.slipbot.telegram-bot-api.plist" "$telegram_plist"
  sleep 1
  launchctl bootstrap system "$telegram_plist"
  launchctl bootstrap system "$wager_plist"
}
trap rollback ERR

sed -e "s|__INSTALL_DIR__|$install_dir|g" \
    -e 's|__LOG_DIR__|/Library/Logs/SlipbotWagerBot|g' \
    "$source_dir/deploy/com.slipbot.wager-bot.plist.template" > "$wager_plist"
sed -e "s|__INSTALL_DIR__|$install_dir|g" \
    -e 's|__LOG_DIR__|/Library/Logs/SlipbotWagerBot|g' \
    "$source_dir/deploy/com.slipbot.telegram-bot-api.plist.template" > "$telegram_plist"
chmod 644 "$wager_plist" "$telegram_plist"
chmod 755 "$install_dir/current/scripts/run_telegram_api.sh"
plutil -lint "$wager_plist" "$telegram_plist"

launchctl bootout system/com.slipbot.wager-bot
launchctl bootout system/com.slipbot.telegram-bot-api
sleep 1
launchctl bootstrap system "$telegram_plist"
sleep 2
launchctl bootstrap system "$wager_plist"
sleep 5

launchctl print system/com.slipbot.telegram-bot-api | grep -q 'state = running'
launchctl print system/com.slipbot.telegram-bot-api | grep -q '/current/scripts/run_telegram_api.sh'
launchctl print system/com.slipbot.wager-bot | grep -q 'state = running'
launchctl print system/com.slipbot.wager-bot | grep -q '/current/.venv/bin/screenshot-to-sheet'

trap - ERR
echo "activation=ok backup=$backup_dir"
