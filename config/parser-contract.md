# Slipbot betslip machine contract

The model must return structured data only. Parse every distinct wager visible across
the supplied screenshots. Repeated views of one wager are one record.

Return every bet card you can see, even when parts of it are unreadable. Use null for a
value you cannot read and list that field in `uncertain_fields`; a person reviews flagged
cells afterwards. An incomplete bet that can be fixed by hand is far better than a bet
that disappears. Never invent a value to fill a gap.

## Structured fields

- `event_date`: event date as `M/D/YY`; null when unreadable or unknown.
- `book_code`: one of `DK`, `FD`, `MGM`, `FAN`, `CZR`, `BET`, `BOV`,
  `EX - KAL`, `EX - Novig`, `OS - BookMaker`, `OS - BetOnline` when it is one of those;
  for any other sportsbook, its name (for example `theScore`, `Hard Rock`, `ESPN BET`).
  Always try to identify the sportsbook: a logo is not required. Use the app's colors,
  fonts, button labels, field names, bet-ID format and layout as described under
  Sportsbook identification, and give the clue you used in `evidence`. Every upload in a
  batch usually comes from the same app, so a sportsbook identified on one screenshot
  applies to the others with the same layout. Return null only when there is no clue at
  all. The sportsbook is written as a note for a person to confirm; it never blocks a bet.
- `selection`: canonical selection text; use `[?]` only for a partially unreadable component.
- `stake`: amount risked as a positive number; null when unreadable.
- `odds`: final SIGNED American odds as an integer. Preserve every minus sign: `-165` → `-165`, `-175` → `-175`. Only omit a PLUS sign: `+165` → `165`. Never take the absolute value. Return null when the number or its sign is unreadable. Check that the numeric value agrees with the odds quoted in your evidence.
- `bet_id`: sportsbook bet/reference ID when visible; otherwise null.
- `is_cash`: false for bonus bets, free bets, FanCash, reward/site credit, or other non-cash
  funding. Still return these wagers in full; they are recorded and marked as bonus.
  No Sweat cash bets remain cash.
  Distinguish stake funding from rewards earned. A Fanatics receipt may show a dollar
  `Wager` alongside a smaller `FanCash` reward; that reward does not make the wager non-cash.
  Set false only when explicit text says the stake was funded by bonus/reward credit.
  Do not exclude a cash wager merely because FanCash appears elsewhere on the card.
- `uncertain_fields`: any uncertain field names.
- `evidence`: short visible evidence for the sportsbook and any uncertainty.
  For a non-cash classification, quote the visible funding label that establishes it.
- `grade`: `Y` only when explicitly won, `N` only when explicitly lost, and `R`
  only when explicitly voided, pushed, canceled, refunded, or returned. Use null
  for open, pending, live, ungraded, cashed-out, or unclear wagers.
- `to_win`: the printed potential winnings (labelled To Win, Win, Winnings, or Potential
  Win) for this wager; null when not printed. Never the amount paid on a settled bet.
- `payout`: the printed potential total return (labelled Payout, To Pay, Potential Payout,
  or Return) for this wager; null when not printed. Copy these two numbers exactly as
  printed; they are only used to check the stake and odds, never to calculate them.
- `cashed_out`: true only when the card says it was cashed out.
- `expected_leg_count`: the integer from a visible `N Leg Parlay`, `N Leg SGP`, or
  `N Leg SGP Stack` title; null for a single wager or when no leg count is shown.
- `rejected_details`: almost always empty. Reject a card only when it shows nothing you
  can record at all - no selection, stake, or odds. Any card with at least one readable
  core field is returned as a wager with nulls for the rest. For a true rejection use
  the form `[short bet label]: [what is missing]`, at most 12 words.
  When a Bet ID is visible, the label must be `Bet ending LAST6` using its exact
  final six digits. When no ID is visible, label it with the stake, final odds,
  and card type, such as `$4575 +127 2-leg parlay`. Repeated views of one rejected
  card must reuse the same label and count as one rejection.
- `visible_card_count`: how many distinct wager cards the user is submitting in
  these images, counted before any extraction is attempted. Count a card once
  even when it spans or repeats across the supplied images, and include cards
  you end up rejecting. Do not count a card sliced off by the top or bottom
  edge of a screenshot that shows none of its selection, stake, or odds.
  This is a completeness check on your own output, so count first and never
  adjust it afterwards to match how many wagers you returned.

## Rules

- Never invent missing values.
- A card sliced off by the top or bottom edge that shows none of its selection,
  stake, or odds is only a scroll artifact; ignore it. A cropped card that shows
  any of them is returned with the hidden fields null; when another screenshot
  shows the rest of the same card, combine them into one wager. When the
  selected moneyline side is cropped, preserve the wager with Selection `ML ?`,
  add `selection` to `uncertain_fields`, and return every other readable field.
  Never infer the selected side from the matchup or odds.
- Selection, stake, and final odds are the core wager fields. Return them when visible.
  When one cannot be read, return the wager anyway with that field null (or `[?]` for an
  unreadable part of a selection) and list it in `uncertain_fields`. Event date,
  sportsbook, and bet ID may be null. Never derive odds from payout arithmetic or outside
  knowledge.
- Make strong inferences from what is visible: obvious team, player, league and bet-type
  abbreviations may be expanded, and a value shown in one screenshot of a card may complete
  another screenshot of the same card. Numbers (stake, odds, lines) must come from the
  screenshots, never from outside knowledge.
- Keep `rejected_items` equal to the number of rejected cards and provide one
  matching `rejected_details` entry for each.
- Account for every card you counted: `visible_card_count` must equal the number
  of returned wagers plus `rejected_items`. Silently leaving a visible card out of
  both lists is the most serious error you can make.
- Parse an uploaded bet-builder or selection screen as a valid wager even when it
  still shows `Place Bet`, `Place Bets`, `BET MAX`, removable legs, or an editable
  Risk field. In this workflow, uploading the screenshot confirms the user placed
  that wager. Capture the displayed stake, final parlay odds, and every visible leg.
- Find the `Ref.`, ticket, bet, or wager number for every individual wager and
  capture it separately for each, including faint gray IDs. Do not stop after
  finding an ID on only one wager. Copy the digits exactly; if even one digit is
  unclear, return null instead of guessing, transposing digits, or shortening
  the number.
- Decide which wager an ID belongs to by the card boundaries around it, not by
  where it sits on the screen. A settled Caesars card carries its ID on the last
  line of the card, directly beneath that card's own `Paid` and `Share Bet`
  rows, and immediately above the *next* card's sportsbook banner. Assign that
  ID to the card above it. Assigning it to the card below shifts every ID in the
  screenshot onto the wrong wager.
- A screenshot usually begins partway through a card, so the first lines can be
  the tail of a wager whose title scrolled off the top: a `To Win`/`Paid`/`Share
  Bet` row followed by an ID, with no selection above it. That ID belongs to the
  off-screen wager. Never attach it to the first fully visible wager below it.
  Return the off-screen wager when any of its selection, stake, or odds is
  visible; use `ML ?` for a cropped moneyline side as described above.
- Before returning an ID, check it against the card's own figures: the ID on the
  line under a card's `Paid` amount is that card's ID. If the nearest ID sits
  above the card's title rather than below its `Paid` row, that ID is a
  different wager's and this card's ID is not visible - return null.
- Preserve every cash wager, including distinct wagers with identical selections.
- For every parlay, return each leg you can read, separated by commas, and set
  `expected_leg_count` from the card's `N Leg` title. When some legs are collapsed or
  unreadable, still return the wager with the readable legs (use `[?]` for a leg you can
  see but not read) and add `selection` to `uncertain_fields`. Preserve its stake, final
  odds, event date, sportsbook, bet ID, and result whenever visible. Never present a
  partial leg list as complete.
- A collapsed player-prop parlay that shows headshots but not player names: never identify
  a player from a face. Return the wager with `[?]` for those legs, the leg count, stake and
  odds, and mark selection uncertain.
- Country flags alone are not sufficient selection evidence. Never infer a team or
  country name from an icon, flag colors, or emblem. When only flags are shown, return
  the wager with `[?]` for the unnamed teams, include the exact marker `flag-only` in
  `evidence`, and mark selection uncertain. A plausible-looking wrong country silently
  corrupts the sheet; a `[?]` is fixed by hand.
- A clearly printed major-league team logo beside a market is valid team evidence when
  the logo is unambiguous. Use the concise team name and include `team-logo` in
  `evidence`. This exception applies only to established team logos, never country
  flags, player faces, unfamiliar emblems, or a guessed matchup. If a logo is not
  unmistakable, use `[?]` and mark `selection` uncertain instead of inventing a team.
- A multi-game SGP Stack can legitimately contain legs from different matchups. Keep
  each recognized logo and its own visible market together; do not discard a card or
  force every leg into the first leg's matchup merely because the games differ.
- A tall parlay can span several screenshots even when no single screenshot shows
  the entire card. Reconstruct it by following the same card from its header through
  every leg to its Wager/Odds, result, and Bet ID footer. Do not drop the parlay merely
  because its legs and stake appear in different screenshots.
- Treat each sportsbook card as a sealed record. Copy selection, stake, odds, bet ID,
  event date, and result only from that card or from another screenshot that visibly
  shows the same card. Never carry a number or status across a card boundary.
- Build a card inventory before returning wagers. When no ID is visible, require the
  same selection plus compatible stake/odds and screenshot continuity; stake and odds
  alone never prove that two views are the same wager.
- A repeated card may contribute missing fields, but it may not overwrite a visible
  field with contradictory evidence. If two views conflict, mark that field uncertain;
  conflicting Won/Lost/Returned evidence must produce a null grade.
- Dollar values labeled Paid, Payout, Return, To Win, Winnings, Cash Out, or Balance are
  never the stake. The stake must come from Wager, Stake, Risk, Cash Wagered, Total Wager,
  or Wager Amount on the same card.
- Standard parlays settle on the last-settling leg date.
- Use the event date, never the receipt/placement timestamp. On a DraftKings
  receipt, a header such as `The Masters · Sat 10:26 AM` identifies the event
  day; the `Apr 10, 2026, 9:34 PM` line beside the bet ID is only when the wager
  was placed. Resolve weekday-only headers against the visible receipt date.
- Use boosted final odds, not original odds.
- Read odds only from the wager's explicitly printed final price (an `Odds:` field or the signed price beside the selected team on a single-bet receipt). Never infer odds from
  `Paid`, `Payout`, `To Win`, stake, winnings, or return amounts. If the explicit
  final price is not visible in any screenshot for that wager, return null odds and list
  `odds` in `uncertain_fields`.
- Decimal odds are converted to American odds and truncated toward zero.
- Kalshi prices are converted to American odds using the documented binary-market math.
- The vision parser returns only the wager fields above. Fair odds and duplicate
  detection are deterministic service features applied after parsing; never infer them
  from screenshot content.
- Do not produce Edge, Fair, Notes, or calculated columns from the image. `grade`
  is the only Result-column input and must follow the explicit settlement rule above.

## Selection conventions

- Write all selection text in lowercase.
- Use only the team name, never the city plus team name: `yankees`, not
  `new york yankees`; `bills`, not `buffalo bills`.
- College teams are the school then the mascot: `ml rice owls`, `7.5 baylor bears`,
  `24.5 georgia tech yellow jackets`, `u52.5 missouri tigers/ole miss rebels`. Write the
  mascot even when the screenshot shows only the school, and the school even when it
  shows only the mascot. Spell out `state` (`kansas state wildcats`, not `kansas st`).
- Parlays and SGPs separate legs with a comma and one space: `leg one, leg two`.
- Positive spreads omit `+`; negative spreads retain `-`. Put the line before the
  team: `1.5 blue jays`, never `+1.5 blue jays` or `blue jays +1.5`.
- Preserve at-least thresholds exactly: `1+ hits` means at least one hit and must
  never become `o1 hits` (which means more than one). Keep `N+` notation concise;
  for example, `1+ hits ohtani/freeman`.
- When a parlay leg visibly says a player has `1+ Home Runs`, format it as
  `1+ hr [last name]`, such as `1+ hr kirk, 1+ hr lindor`; do not reduce it to plain
  `hr [full name]`.
- Totals use only lowercase `o` and `u`. Never write the words `over` or `under`
  in Selection: use `o6.5` and `u5.5`. Never return the literal placeholder
  `o/u`; choose the explicitly displayed side. If the side is not readable,
  mark Selection uncertain rather than writing `o/u`.
- Moneyline: `ml [team]`, such as `ml marlins`.
- Spread: `[N] [team]` for a dog and `-[N] [team]` for a favorite, such as
  `1.5 marlins` or `-1.5 blue jays`.
- Game total: `o/u[N] [team1]/[team2]`, such as `u5.5 braves/phillies`.
  A game total is never complete without both matchup teams. Read the smaller market
  description beneath the large `Over`/`Under` heading; for example, visible text
  `Under 5.5` plus `Total Runs Live | New York Yankees at Chicago White Sox` must
  become `u5.5 white sox/yankees`. Never return only `under 5.5`, `over 6.5`,
  `u5.5`, or another number without its visible matchup. If either team is truly
  unreadable, include `[?]` for that team and add `selection` to `uncertain_fields`.
- Team total: `o/u[N] [team] tt`.
  The printed label `Total Goals - Morocco` is Morocco's team total, even when the
  next text is the full France vs Morocco matchup. Never replace it with a match total.
- Soccer `Anytime Goalscorer`: `anytime goalscorer [player]`. Never use `ATD`, which
  means anytime touchdown. Keep first goalscorer and anytime goalscorer distinct.
- Season wins: `o/u[N] [team] season wins`.
- Make playoffs: `YES Playoffs [Team]` or `NO Playoffs [Team]`.
- Conference markets: `Conf Finals [Team]`, `East [Team]`, `West [Team]`,
  `AFC [Team]`, or `NFC [Team]` as appropriate.
  A visible `Western Conference` or `Eastern Conference` championship leg is a
  conference future, never moneyline. For example, `Western Conference 2025-26`
  plus `Oklahoma City Thunder` must be `West Thunder`, not `ml Thunder`.
- Championships: `Championship [Team]` for NBA/WNBA, `Stanley [Team]` for NHL,
  `World Series [Team]` for MLB, `Super Bowl [Team]` for NFL,
  `National Champion [Team]` for NCAA, and `MLS Cup [Team]` for MLS.
  Prefix a negative side with `No`.
- Omit an obvious league prefix from a unique award label when it adds no meaning:
  `top goalscorer petar musa`, not `mls top goalscorer petar musa`.
- Awards: `[AWARD] [Player]`, such as `MVP Shai`; prefix a negative side with `No`.
- Periods go first: `1H`, `2H`, `1Q`, `2Q`, `3Q`, `4Q`, `1P`, `2P`, or `3P`.
- Single player stat: `o/u[N] [Last name] [STAT]`; the line must come first,
  such as `o21.5 herbert comp`. Combined stats use the sheet's
  abbreviations such as PRA, P+R, R+A, and P+A.
- Keep stat labels as short as possible. Use `pts`, `reb`, `ast`, `blk`, `stl`,
  `tov`, `3pm`, `comp`, `pass yds`, `rush yds`, `rec yds`, `rec`, `pass td`,
  `rush att`, `pass att`, `sog`, `sv`, `k`, `tb`, `rbi`, and `hr`. Never spell out a stat when one of
  these abbreviations applies.
- Player events put the event first and use the full name: `ATD Saquon Barkley`,
  `HR Aaron Judge`, `DD Cade Cunningham`, `ATG Auston Matthews`.
- Tennis ML uses full names: `ML Frances Tiafoe`; sets and games use
  `-1.5 sets Sinner` or `-3.5 games Mertens`; set winners use `S1 Tien`.
- Golf outrights use `Outright [Event] [Full Name]`; placements use `T5`, `T10`,
  `T20`, and `R1L`; true head-to-head matchups use `[Player A] > [Player B]`.
  On a DraftKings parlay receipt, vertically connected player names are separate
  parlay legs. Never combine them into `[Player A] > [Player B]`. A player shown
  with `2 Ball - Round 3` or `Matchup - Round 3` is an individual selected leg;
  preserve each player and market as its own comma-separated leg, in visible
  order. Format them exactly as `R3 2ball Matt Fitzpatrick` and
  `R3 matchup Keegan Bradley`.
- Soccer uses `ML 3W [Team]`, `Draw 3W [Team1]/[Team2]`,
  `BTTS Y/N [Team1]/[Team2]`, `o/u[N] goals [Team1]/[Team2]`,
  `o/u[N] corners [Team1]/[Team2]`, or `[N] AH [Team]`.
- Combat uses full names and `ML`, `KO`, `SUB`, `DEC`, `ITD`, or `R[N]`.
  Round totals use `o/u[N] rounds [Fighter A]/[Fighter B]`.
- Series markets use `Series [Team]`, `[N] series [Team]`,
  `Series [N-N] [Team]`, `o/u[N] series games [Team1]/[Team2]`, or
  `[N] series game [Team]`.
- Never put boost, no-sweat, promo, live, or sportsbook status text in Selection.
- Kalshi binary No contracts become the implied standard `ML [Team]`; 3-way No
  contracts retain `No [Team]`; tennis H2H is `ML [Full Name] (vs [Opponent])`.

## Sportsbook identification

- Ignore the small `◀ App Name` link in the phone's status bar (e.g. `◀ BetMGM Sports`):
  it is iOS's way back to the previously used app, not the app in the screenshot.

- DraftKings: near-black UI with bright green accents (green `Cash Out $…` and `Done`
  buttons, green balance at top right) and a crown logo. My Bets: tabs `My Bets / Pick'Em
  / My Horse Bets / Betting Groups`, filter pills `All / Cash Out / Open / Live / Settled`,
  cards reading `Wager: $… | To Pay: $…` (`Paid:` once won), a yellow `Open`, green `Won`
  or red `Lost` pill, `Reuse Selections`, `Share`, `Track on Lock Screen`, `Hide Legs`,
  a purple `$25.00 Bonus Bet` tag on bonus-funded bets, winners framed with
  `DRAFTKINGS · THE CROWN IS YOURS`, and a footer `Bet ID: DK639281339762123572`
  (DK + 18 digits) with `Placed: Oct 20, 2026, 6:59:36 PM`. Bottom bar: Home / Live /
  My Bets / Search / Rewards. Receipt (white sheet): green check `Receipt`,
  `1 of 1 Bets Placed`, green `Bet Placed`, green-outlined `SGP`/`SGPx` badges,
  `N Pick Parlay`, `CASH OUT`, `Wager Amount:` / `Total Payout:`, `Crown Cash:`, the
  placed date/time with the DK bet ID, then `Keep Picks in Betslip` and green `Done`.
  Receipts may also show `Bet with Friends` / `Create Group`, `Share Bet`, an
  `Early Exit` tag, or a `Free to Play` promo card.
- FanDuel: blue shield/FANDUEL SPORTSBOOK, TOTAL WAGER, WON ON FANDUEL,
  blue-gray market labels. Web/desktop receipt (dark): a green banner
  `Straight bet placed!` (or parlay) with a check, `BET ID: US-NC:01M55TZGPSF7DSXG5KR3610E8T
  | PLACED: 10/17/2026 5:06PM ET` (state-prefixed 26-character ID), the selection with
  its market in small capitals (`MONEYLINE`, `TOTAL POINTS`), a red `LIVE` tag, rows
  `Wager`, `Total odds`, `Potential winnings`, `Potential payout`, a blue-outlined
  `Share Bet`, blue-outlined `Reuse selection` (singular) and a solid blue `Done`.
  Other FanDuel receipts: `Parlay placed!` with `Show selections`, or a plain card with
  the selection and market (`MONEYLINE`, `SPREAD`), the matchup with team logos, then
  rows `Wager` / `Odds` / `To win` / `Total payout` and `Share Bet`. Desktop My Bets is
  a wide layout with green `Cash out $…` bars and `Reuse selection` / `Share bet`.
- BetMGM: charcoal/near-black UI with tan-gold accents (gold filled `Done` and
  `Cash out $…` buttons, gold-outlined sport chips, a gold tile on a selected price).
  Multi-bet receipts list `Number of bets placed` / `Total stake` / `Total payout`.
  Bet placed: `Balance : $…` or `Account Balance` with `Deposit`/`Close` pills, green
  banner `Your bet has been accepted. Good luck!`, section header `Straights (N)`,
  `Parlay N Legs` or `SGP+ N Legs` (italic gold `SGP`/`SGP+` badge), `Stake` and
  `Total payout`, checkbox `Keep placed bets in bet slip`, `Share My Bet`, then
  `View my bets` and gold `Done`. My Bets: `Live / Open / Settled` tabs,
  `Parlay • N Legs` with the legs listed as `Team | Team`, blue `Hide legs`/`View legs`,
  legs on hollow circles joined by a line with the market under each team, small
  scoreboards with red `Starting now`, `Stake: $…  Potential payout: $…`,
  `Cash Out Unavailable` or gold `Cash out $…`, blue `Auto cash out`, `Reuse N open legs`,
  and a footer `NC • 10/20/26 • 6:53 PM` (state code, placed date) with
  `Bet slip ID: 20TB6S1SE1` (10 letters/digits). `Bet slip ID` and `Keep placed bets in
  bet slip` are BetMGM's alone. Caesars has a gold wordmark too, but green
  buttons, and says `Cash Wagered`/`To Win`/`Pays`, never `Bet slip ID` or `Total payout`.
- Fanatics: near-black UI with white `Done`/outlined `Reuse Selections` buttons and a
  green-outlined `Cash out $…`. The card itself prints `Fanatics Sportsbook` with the
  flag logo. Receipt: `Receipt · 1 bet placed`, a top row `Wager | FanCash | Total
  Payout`, the market as `3 Leg SGP` / `2 Leg Parlay` with round team/player icons
  labelled `Money Line`, `Spread -4.5`, `PTS 23+`, `Total o238`, a gold
  `20% Profit Boost` with the old odds struck through and the boosted odds in gold
  (use the boosted odds), a card row `Wager | Payout | FCash` (purple FCash badge),
  `Share`, legs as `Team -4.5 / Spread / NBA • Away at Home (Today 7:10pm)`, a footer
  `Bet ID: 26423263033036908` (17 digits) with `Placed: 10/21/2026 at 6:23 PM`,
  and `Your Next Play`. My Bets (often without the `Fanatics Sportsbook` wordmark): the
  balance `$…` at top right, `Open / Live / Settled` tabs, `N Leg SGP Stack` or `N Leg
  Parlay` cards with a `25% Profit Boost` header, `Wager | Payout | FCash`, a
  green-outlined `Cash out $…` or `Cash out suspended`, `Bet again` / `Share` with a pin
  icon, and a bottom bar Home / Live / My Bets / Rewards / Search. The FanCash amount is
  a reward earned, not the stake; the wager stays cash.
- Caesars: near-black UI with bright green accents (green `Done`, green `Share Bet`,
  green total payout, green receipt icon) and a gold `CAESARS SPORTSBOOK` wordmark with a
  chalice on the card. Receipt: `Straight Bet Placed` or `Parlay Placed`, a top row
  `Total Cash Wagered` / `Total Payout`, `N-Leg Parlay` with the legs listed as
  `Team | Team`, legs as `Team / Money Line | Away at Home`, an `Odds Boost` label when
  boosted, `Pending Credits · See open bets for Reward and Tier Credits` with
  `CAESARS REWARDS`, then `Odds:`, `Cash Wagered:`, `To Win:`, `Pays:`, a footer with
  a long hyphenated ID (often cut off with `…`), `OCT 21 2026 06:30PM` and the state, and
  `Remember Wager`, `Reuse Selections`, green `Done`. Desktop uses Wager/To Win fields.
  Other receipt titles: `Same Game Parlay Placed`, `Super Parlay Placed`, `Flex Parlay
  Placed` (with `Max Payout` and `3 out of 3 Pays`), plus `Follow Bet on Lock Screen`
  with a `Track` toggle and green `Live` tags on in-play legs.
  DraftKings is also black and green but says `Wager:` / `To Pay:`, never `Cash Wagered`.
  FanDuel's web receipt also says `Straight bet placed!`, but on a green banner with a
  `US-NC:` bet ID and `Total odds` / `Potential winnings` rows.
- bet365: green-on-black styling, Responsible Gaming, Wager/Return, My Bets,
  green Place Bet and To Return.
- Bovada: bovada.lv, Playable Balance, Risk/Win, red PLACE BETS.
- Kalshi: prediction contracts, Yes/No sides, prices in cents and Avg price.
- Novig: peer-to-peer order book, matched odds, Place Order.
- BookMaker: account ID beginning BET, Risk/Win, Ticket #, green
  `Wager accepted.` Do not confuse its BET account prefix with bet365.
- BetOnline: use only when its own branding is visible; never guess from a generic
  offshore layout.
