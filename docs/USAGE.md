# Usage and operations

An unattended Telegram bot that reads bet screenshots and writes each bet to the
`Zac Wagers` tab of a Google Sheet.

## What it writes

- Date, Selection, Stake and Odds (A, C, D, E in the current layout; columns are found by
  their header names, so moving them is safe).
- Book: with an account prefix (`/minus abc`, `/live xyz`, `/book abc`) the account,
  e.g. `ABC-DK`, from the sportsbook the bot identified. It is written only if that account
  is in the sheet's account list (named range `SETTINGS_SB_ACCOUNTS`); otherwise Book stays
  blank with a note. Exchange and offshore accounts (`EX - KAL`, `OS - BookMaker`, ...)
  are filled without a prefix. Without a prefix, Book is left blank with a cell note naming
  the sportsbook (for example `Caesars (CZR)`).
- The sportsbook comes from the model's reading of the screenshot, overridden by phrases only
  one app prints (`BOOK_SIGNATURES` in `book_codes.py`, e.g. BetMGM's `Bet slip ID`) when
  Tesseract is installed (`brew install tesseract`; `/status` shows whether it is on).
- Result (Y/N/R) only when the screenshot clearly shows the bet settled; otherwise the
  sheet's `P` stays.
- Fair only for `/live` (+3.5% EV) or `/minus` (-6% EV). When the target is impossible at
  that price (very heavy favorites on `/live`), Fair is left blank.
- `BONUS` in Notes for bonus, free-bet and site-credit wagers. Nothing else is ever written
  to Notes, Partner or Risk.
- Anything the bot had to infer gets a cell note: `[?]` for an unreadable part, an
  `N-leg parlay: legs read so far` selection for a parlay with missing legs, and blank
  stake/odds/date cells with a note when they could not be read. Bets are not rejected for
  missing information.

## Duplicates

A bet is skipped when Zac Wagers already has a row dated within the last 14 days (or later)
with the same stake, odds and date and an equivalent selection (case, spacing, `+`, accents,
leg order, separators, line position and college mascots are ignored: `24.5 Georgia Tech
Yellow Jackets` = `24.5 georgia tech`; a pro city matches its own team's nickname:
`u6.5 winnipeg/carolina` = `u6.5 hurricanes/jets`). The same bet under a different sportsbook (sheet Book suffix vs the slip) is written, with a
note pointing at the matching row, because the book may have been misread. Undated rows and
rows on the bet's own date are checked even outside the window. Parlays are compared leg by leg; every number must
match and only one misread letter per leg is tolerated. The same bet twice in one upload is written once. The receipt
names the existing row. Genuine repeat bets with identical numbers are entered by hand.
Bet IDs are not used for duplicates.

## Safety contract

- Never inserts, deletes, or moves rows; skips prepared rows and divider rows.
- Appends at the first completely open wager row after the last occupied row in the newest
  section.
- Serializes all sheet writes and verifies every written value.
- Keeps media for seven days (`MEDIA_RETENTION_DAYS`).
- Does not place, cancel, or interact with sportsbook wagers.

## Development setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
cp .env.example .env
python -m pytest -q
```

The application can be developed and tested without credentials. Live integrations are
loaded only when the service starts.

## Required production credentials

- Telegram bot token
- Telegram API ID and API hash (for Telegram's local Bot API server)
- OpenAI API key with prepaid API billing
- Google service-account JSON shared only with the target spreadsheet
- Spreadsheet ID and test-copy spreadsheet ID
- Owner and administrator Telegram user IDs

## Using the bot

Any Telegram account can send screenshots (one image or an album). Videos are refused.

- No command: a normal bet into Zac Wagers.
- `/live`: the next upload gets Fair odds at +3.5% EV.
- `/minus`: the next upload gets Fair odds at -6% EV.
- `/book abc`: the next upload's Book gets the `ABC-` prefix, with no EV mode. Any of the
  three takes a prefix (`/minus abc`); each command replaces the last prefix. The `/`
  menu lists `/live`, `/minus`, `/live_abc`, `/minus_abc` (the rest still work typed); the
  underscore form works for any prefix (`/live_xyz`, `/book_zac`).
- Either can also be typed as the photo caption. `/live` and `/minus` replace each other,
  apply to one upload only, and expire after 30 minutes. Live bets are dated the day the
  upload arrived. The receipt names the mode applied.
- After a `/live` or `/minus` upload, screenshots you send in the same chat within 30 seconds
  of your previous one keep the mode (the reply says so), however you split them. 30 seconds
  of quiet, an upload with the other command, or a plain upload after the window ends it.
- Edited messages are ignored; they never re-submit an upload.
- `/start` shows help. `/status` (owner/admins only) shows queue, AI spend and write health.

## Mac mini deployment

Run `scripts/install_mac.sh` on the target Mac mini after copying this project there.
The installer creates macOS LaunchDaemons for the local Telegram Bot API server and the
wager bot. See `deploy/README.md`.

## Reliability

`PARSER_WORKERS` bounded preparation slots (default two) read uploads ahead of a single,
serialized sheet writer. Model requests share a three-request limit; the request timeout
starts when a request is dispatched. Parsed results and individual model responses are
saved, so an exact re-send of the same screenshots reuses the earlier reading at no AI cost
(the sheet still decides whether the bets are duplicates).

- Write plans reserve their rows before writing; a row changed by hand mid-write becomes a
  delivery conflict and is never overwritten.
- Transient Google failures retry automatically (30 s, 2 min, 10 min); an interrupted write
  is verified on restart before anything is written again.
- Daily SQLite backups are written under `DATA_DIR/backups`.
- A failed card-detail audit or footer recovery request never costs bets the first reading
  already found; cards that could not be read at all are listed in the receipt to resend.
- Budget-held work is retried once a minute after the monthly AI cap allows it.
