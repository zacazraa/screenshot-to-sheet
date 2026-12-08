#!/bin/zsh
set -euo pipefail

install_dir="/Library/Application Support/SlipbotWagerBot"
cd "$install_dir"

if [[ ! -f "$install_dir/.env.live" ]]; then
    cp -p "$install_dir/.env" "$install_dir/.env.live"
fi
cp -p "$install_dir/.env.live" "$install_dir/.env.test"

if grep -q '^LIVE_MODE=' "$install_dir/.env.test"; then
    sed -i "" 's/^LIVE_MODE=.*/LIVE_MODE=false/' "$install_dir/.env.test"
else
    echo 'LIVE_MODE=false' >> "$install_dir/.env.test"
fi

test_data_dir="$install_dir/data-test"
if grep -q '^DATA_DIR=' "$install_dir/.env.test"; then
    sed -i "" "s|^DATA_DIR=.*|DATA_DIR=$test_data_dir|" "$install_dir/.env.test"
else
    echo "DATA_DIR=$test_data_dir" >> "$install_dir/.env.test"
fi

cp -p "$install_dir/.env.test" "$install_dir/.env"
chown _slipbotwager:staff "$install_dir/.env"
chmod 600 "$install_dir/.env"
mkdir -p "$test_data_dir"
"$install_dir/current/.venv/bin/python" "$install_dir/current/scripts/prepare_test_environment.py"
launchctl kickstart -k system/com.slipbot.wager-bot
grep '^LIVE_MODE=' "$install_dir/.env"
grep '^DATA_DIR=' "$install_dir/.env"
echo "test_mode_restart=ok"
