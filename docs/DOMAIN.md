# Screenshot to Sheet Domain Context

## Parsing goal

The bot turns uploaded betslip screenshots into wager rows in Zac Wagers. Accuracy of the
wager itself is primary. The Book column is always left blank for a person to fill in; the
detected sportsbook is a note on that cell.

## Domain terms

### Bet card

A visually distinct wager shown in uploaded media. Every visible bet card becomes a row,
with cell notes on anything inferred or unreadable, unless it duplicates a row already in the
sheet. A card must never disappear silently.

### Wager observation

One reading of a bet card from a screenshot group, second-pass audit, card-detail audit or
targeted footer recovery. Several observations may describe the same wager.

### Core wager fields

Selection, stake, and odds. Numeric values require visible support and are never invented
from outside knowledge. When one cannot be read, the row is still written with that cell
blank (or `[?]` in Selection) and a note.

### Optional wager metadata

Event date and sportsbook. They may be inferred from strong evidence or left blank. Their
absence must not prevent an otherwise reliable wager from being accepted.

### Settled grade

The explicit visible outcome of a settled wager. Win or loss is recorded only from clear
settlement evidence. Scores, payout arithmetic, and outside sports knowledge do not establish
the grade. Voids, pushes, cash-outs, and suspended wagers are not forced into win or loss.

### Trustworthy bet ID

A sportsbook identifier that is visibly supported and valid for its known format. Different
trustworthy IDs establish different wagers even when the wager fields are otherwise identical.
Missing, malformed, or uncertain IDs are not safe duplicate keys.

### Strong inference

A field interpretation supported by multiple compatible observations or by explicit visible
text plus consistent surrounding context. Obvious team, player, league, and bet-type
abbreviations may be expanded. Numeric wager information cannot be inferred without visible
support in the uploaded media.

### Generic long parlay

A parlay whose complete leg list cannot be read is written as `N-leg parlay: legs read so far`
with a note. A partial leg list must never be presented as complete.

### Reconciliation

The deterministic decision process that turns all observations into chronologically ordered
wagers with review notes. It owns identity matching within one upload, evidence ranking,
merging, conflict notes and parlay completeness. Reconciliation finishes before Sheet delivery.

### Duplicate

A bet whose stake, odds, date and equivalent selection match a Zac Wagers row dated within
the last 14 days (or later), or another bet in the same upload. Duplicates are skipped and
named in the receipt; identical repeat bets are entered by hand.

### Complete accounting

Every visible bet card is written, skipped as a duplicate, or listed in the receipt to
resend. The receipt says INCOMPLETE when the model counted cards it did not return.

## Accuracy policy

- Infer strongly when independent evidence agrees.
- Preserve different wagers when trustworthy bet IDs differ.
- Merge no-ID or uncertain-ID observations only when core fields and chronological/overlap
  evidence strongly establish that they are the same card.
- Resolve conflicts in selection, stake, or odds by the best-supported reading and leave a
  cell note naming the disagreement.
- Fill a blank or explicit unknown from stronger late evidence, but never silently overwrite a
  conflicting delivered core field or settled grade.
- Use only evidence from the uploaded media and internal normalization; do not use internet
  lookup to reconstruct wagers.
- Perform targeted additional audits when observations conflict, core fields remain uncertain,
  cards go unaccounted, or a parlay's legs are incomplete.
- Preserve parser-versioned caching so exact reuploads require no additional model usage.

## Release standards

- 100% of visible bet cards accounted for.
- At least 99% exact accuracy for selection, stake, and odds on wagers written without notes.
- 100% correct settled grading.
- Zero duplicate rows from re-uploads.
- Zero incomplete wagers presented as complete (every inferred cell carries a note).
- Sportsbook and event-date accuracy are measured separately and do not lower the core score.
