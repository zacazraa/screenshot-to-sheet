#!/bin/zsh
set -euo pipefail

install_dir="/Library/Application Support/SlipbotWagerBot"
spreadsheet_id="1_E5H0mNyX_lPk5Sc4geSj1OozdcKQHO47hPaw9GzOSk"
cd "$install_dir"

if [[ ! -f "$install_dir/.env.live" ]]; then
  echo "Missing $install_dir/.env.live; refusing to activate live mode." >&2
  exit 1
fi

live_data_dir="$(/usr/bin/sed -n 's/^DATA_DIR=//p' "$install_dir/.env.live" | /usr/bin/tail -n 1)"
if [[ -z "$live_data_dir" || "$live_data_dir" == *data-test* ]]; then
  echo "Invalid live DATA_DIR; refusing to activate live mode." >&2
  exit 1
fi

# Test mode replaces .env and DATA_DIR with an isolated test copy. Restore the
# saved live environment before enabling LIVE_MODE so production never shares
# test fingerprints, batches, or usage history.
cp -p "$install_dir/.env.live" "$install_dir/.env"
chown _slipbotwager:staff "$install_dir/.env"
chmod 600 "$install_dir/.env"

"$install_dir/current/.venv/bin/python" -c \
  'from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
c = Credentials.from_service_account_file(
    "/Library/Application Support/SlipbotWagerBot/google-service-account.json",
    scopes=["https://www.googleapis.com/auth/spreadsheets"],
)
s = build("sheets", "v4", credentials=c, cache_discovery=False)
x = s.spreadsheets().get(
    spreadsheetId="1_E5H0mNyX_lPk5Sc4geSj1OozdcKQHO47hPaw9GzOSk",
    ranges=["'"'"'Zac Wagers'"'"'!A1:G8"],
    includeGridData=False,
).execute()
assert x["properties"]["title"] == "Slipbot Advisory"
print("service_account_access=ok")'

/usr/bin/sed -i "" 's/^LIVE_MODE=.*/LIVE_MODE=true/' "$install_dir/.env"
/bin/launchctl kickstart -k system/com.slipbot.wager-bot
/usr/bin/grep '^LIVE_MODE=' "$install_dir/.env"
/usr/bin/grep '^DATA_DIR=' "$install_dir/.env"
echo "restart=ok"
