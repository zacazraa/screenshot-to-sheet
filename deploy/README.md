# Mac mini deployment

Deployment is intentionally deferred until the bot passes the historical evaluation.

## Before installation

Create these credentials:

1. Telegram bot token from BotFather.
2. Telegram API ID and API hash from `my.telegram.org`.
3. OpenAI API key with prepaid billing, automatic recharge disabled, and a $5 project limit.
4. Google Cloud service account with the Sheets API enabled.
5. Share only the test-copy spreadsheet with the service-account email as Editor.
6. Record the owner and administrator Telegram numeric user IDs.

## Install

Copy the complete project folder to the Mac mini, open Terminal in it, and run:

```bash
sudo ./scripts/install_mac.sh
```

Place the Google JSON credential at:

```text
/Library/Application Support/SlipbotWagerBot/google-service-account.json
```

Then restrict it to the bot account:

```bash
sudo chown _slipbotwager:staff "/Library/Application Support/SlipbotWagerBot/google-service-account.json"
sudo chmod 600 "/Library/Application Support/SlipbotWagerBot/google-service-account.json"
```

Then run the guided configuration:

```bash
sudo -u _slipbotwager "/Library/Application Support/SlipbotWagerBot/current/.venv/bin/slipbot-configure"
sudo "/Library/Application Support/SlipbotWagerBot/current/scripts/verify_install.sh"
```

Keep `LIVE_MODE=false` until the acceptance suite passes. Restart services with:

```bash
sudo launchctl kickstart -k system/com.slipbot.telegram-bot-api
sudo launchctl kickstart -k system/com.slipbot.wager-bot
```

Logs:

```text
/Library/Logs/SlipbotWagerBot/
```
