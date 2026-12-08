# screenshot-to-sheet

A Telegram bot that reads sportsbook bet slips from screenshots and screen recordings and writes each bet as a checked row in Google Sheets. It has run unattended on a Mac mini since September 2026.

## What it does

1. You send the bot a batch of screenshots or a screen recording of your open bets.
2. It finds every bet card and reads the selection, stake, odds, and bet ID. It cross checks them across overlapping frames.
3. It writes clean rows to the sheet and verifies each write.
4. Anything it is not sure about is rejected with a reason. Nothing is guessed and nothing disappears silently.

## Why I built it

Two of us were typing hundreds of bets into a tracking spreadsheet by hand each week. It was slow and the errors were expensive. I wanted the typing gone without trusting a vision model blindly.

## What makes it hard

* **The same bet shows up many times.** A scrolling video shows each card in dozens of frames, often cropped. The bot merges those readings into one bet and refuses to merge two real bets that only look alike.
* **Models misread numbers.** A stake of $1,501 read as $1,601 is a real cost. Every number needs visible support, and readings that disagree are rejected, not averaged.
* **The sheet is shared.** People edit it while the bot writes. The bot reserves rows, never moves or deletes anything, and stops if a row changed under it.
* **It runs with nobody watching.** It survives restarts, retries from saved work without paying for the same model call twice, and enforces its own monthly spending cap.

## Results

* In daily use since September 2026.
* 391 tests, all offline, no credentials needed. They run in about 2 seconds.
* CI runs the tests and the linter on every push.
* Recognizes five sportsbooks from the wording on their receipts, so a misread logo does not put a bet under the wrong book.

I have not published an accuracy number yet. A hand labeled test set is the next piece of work.

## How to run it

You need Python 3.12.

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q
ruff check src scripts tests
```

To run the bot for real you need a Telegram bot token, an OpenAI API key, and a Google service account with access to one spreadsheet. `.env.example` lists every setting. [docs/USAGE.md](docs/USAGE.md) covers the commands and deployment.

## Where to look

* `src/slipbot/reconciliation.py`: how several readings of one card become one bet, and when they are refused
* `src/slipbot/sheets.py`: writes are serialized, reserved, and verified
* `src/slipbot/budget.py`: spend is reserved before each model call and settled after
* `src/slipbot/parser.py`: the reading pipeline, including the targeted rereads
* [docs/DOMAIN.md](docs/DOMAIN.md): the rules the bot follows, in plain words

## Notes on this copy

This is a cleaned copy of a private project. Names, account labels, and bet IDs in the tests are changed, and the receipt text fixtures are made up. The code and the tests are otherwise the same as what runs.

## How it was built

I designed the workflow and the safety rules, and I run it. Claude Code and Codex wrote much of the code under those rules.
