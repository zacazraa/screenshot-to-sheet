from __future__ import annotations

import re

BOOK_ALIASES: dict[str, str] = {
    "DK": "DK",
    "DRAFTKINGS": "DK",
    "FD": "FD",
    "FANDUEL": "FD",
    "MGM": "MGM",
    "BETMGM": "MGM",
    "FAN": "FAN",
    "FANATICS": "FAN",
    "CZR": "CZR",
    "CAESARS": "CZR",
    "BET": "BET",
    "BET365": "BET",
    "BOV": "BOV",
    "BOVADA": "BOV",
    "EX - KAL": "EX - KAL",
    "KALSHI": "EX - KAL",
    "EX - NOVIG": "EX - Novig",
    "NOVIG": "EX - Novig",
    "OS - BOOKMAKER": "OS - BookMaker",
    "BOOKMAKER": "OS - BookMaker",
    "OS - BETONLINE": "OS - BetOnline",
    "BETONLINE": "OS - BetOnline",
    "ESPN": "ESPN",
    "ESPN BET": "ESPN",
    "ESPNBET": "ESPN",
    "HR": "HR",
    "HARD ROCK": "HR",
    "HARD ROCK BET": "HR",
    "HARDROCK": "HR",
    "SCO": "SCO",
    "THESCORE": "SCO",
    "THESCORE BET": "SCO",
    "UD": "UD",
    "UNDERDOG": "UD",
    "PP": "PP",
    "PRIZEPICKS": "PP",
}


def normalize_prefix(prefix: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", prefix).upper()
    if not 2 <= len(cleaned) <= 12:
        raise ValueError("prefix must be 2-12 letters or numbers")
    return cleaned


def resolve_book(prefix: str | None, detected_code: str | None) -> str | None:
    """The Book cell: exchange and offshore accounts as-is, others need a prefix."""
    if not detected_code:
        return None
    normalized = BOOK_ALIASES.get(detected_code.strip().upper())
    if not normalized:
        return None
    if normalized.startswith(("EX - ", "OS - ")):
        return normalized
    if not prefix:
        return None
    return f"{normalize_prefix(prefix)}-{normalized}"


BOOK_NAMES: dict[str, str] = {
    "DK": "DraftKings",
    "FD": "FanDuel",
    "MGM": "BetMGM",
    "FAN": "Fanatics",
    "CZR": "Caesars",
    "BET": "bet365",
    "BOV": "Bovada",
    "EX - KAL": "Kalshi",
    "EX - Novig": "Novig",
    "OS - BookMaker": "BookMaker",
    "OS - BetOnline": "BetOnline",
    "ESPN": "ESPN BET",
    "HR": "Hard Rock",
    "SCO": "theScore",
    "UD": "Underdog",
    "PP": "PrizePicks",
}


def book_display_name(detected_code: str | None) -> str | None:
    """Readable sportsbook for the Book cell note, e.g. 'Caesars (CZR)'."""
    if not detected_code or not detected_code.strip():
        return None
    code = BOOK_ALIASES.get(detected_code.strip().upper())
    if not code:
        return detected_code.strip()
    name = BOOK_NAMES[code]
    short = code.removeprefix("EX - ").removeprefix("OS - ")
    return name if name.casefold() == short.casefold() else f"{name} ({short})"


# Printed phrases only one sportsbook's app uses, matched against local OCR of
# the screenshots. They pin the book when the model is unsure or misreads it.
BOOK_SIGNATURES: dict[str, tuple[str, ...]] = {
    # Loose on purpose: phone screenshots arrive compressed and OCR misreads
    # letters ("Keep placed bets in bet slip" -> "koop placed bets in bot stip").
    "MGM": (
        r"placed\s+bets\s+in\s+b[eo]t",              # "Keep placed bets in bet slip"
        r"share\s+my\s+bet",                           # bet-placed confirmation
        r"your\s+bet\s+has\s+been\s+accepted",        # green "...Good luck!" banner
        r"reuse\s+\d+\s+open\s+legs?",                # open parlay card button
        r"b[eo]t\s*slip\s*(?:id)?\s*:",                # "Bet slip ID: 20TB6S1SE1"
        # My Bets footer "NC • 10/20/26 • 6:53 PM": state code, placed date, time.
        r"\b(?:AZ|CO|DC|IL|IA|KS|KY|LA|MA|MD|MI|MS|NC|NE|NJ|NV|NY|OH|PA|TN|VA|WV|WY)"
        r"\s*[+•·.]?\s*\d{1,2}[/(]\d{1,2}[/(]\d{2}\s*[-•·+.]?\s*\d{1,2}:\d{2}",
    ),
    "DK": (
        r"\b[d0o]k\d{15,}",                             # bet ID "DK639281339762123572"
        r"pick'?\s*em",                                 # My Bets tabs: Pick'Em,
        r"my\s*horse\s*bets",                           #   My Horse Bets,
        r"betting\s+groups",                            #   Betting Groups
        r"to\s+pay\s*:",                                # "Wager: $25.00 | To Pay: $130.00"
        r"track\s*on\s*lock",                           # "Track on Lock Screen"
        r"crown\s+(?:cash|is\s+yours)",                 # receipt "Crown Cash", winner banner
        r"of\s*\d+\s+bets\s+placed",                   # receipt "1 of 1 Bets Placed"
        r"wager\s+amount",
        r"keep\s+picks",                                # receipt "Keep Picks in Betslip"
    ),
    # Not "Reuse Selections" (DraftKings, Fanatics and Caesars all print it), nor
    # "Straight bet placed" (Caesars and FanDuel), nor "Potential payout" (BetMGM, FanDuel).
    "FAN": (
        r"fanatics",                                     # "Fanatics Sportsbook" on the card
        r"fan\s*cash",                                   # "Wager | FanCash | Total Payout"
        r"placed:\s*\d{1,2}/\d{1,2}/\d{4}\s+at",           # "Placed: 10/21/2026 at 6:23 PM"
        r"your\s+next\s+play",
        r"bet\s+again",                                  # My Bets card buttons "Bet again | Share"
        r"sgp\s+stack",                                  # "3 Leg SGP Stack"
        r"cash\s*out\s+suspended",
        r"wager\s+payout\s+\S{0,3}\s*cash",               # "Wager Payout FCash" (logo misread)
        r"my\s*bets\s*=?\s*rewards",                     # nav "Home Live My Bets Rewards Search"
    ),
    "CZR": (
        r"caesars",                                      # CAESARS SPORTSBOOK / REWARDS
        r"cash\s+wagered",                               # "Total Cash Wagered", "Cash Wagered:"
        r"pending\s+credits",
        r"tier\s+credits",                               # "...for Reward and Tier Credits"
        r"remember\s+wager",
        r"\bpays\s*:",                                   # "Pays: $170.00" (DraftKings: "To Pay:")
    ),
    "FD": (
        r"potential\s+winnings",                         # receipt rows: Wager, Total odds,
        r"total\s+odds",                                 #   Potential winnings, Potential payout
        r"\bus-[a-z]{2}\s*:\s*[0-9a-z]{10,}",             # "BET ID: US-NC:01M55TZGPSF7..."
        r"reuse\s+selection\b",                          # singular; others say "Selections"
        # Receipt rows "Odds / To win / Total payout".
        r"to\s+win\s+\$?[\d,.]+\s*\n\s*total\s+payout",
    ),
}


def book_from_text(texts: list[str]) -> str | None:
    """The one sportsbook whose signature phrases appear in these screenshots.

    None when no signature matches, or when signatures of two books appear
    (a mixed upload): the model's reading stands then.
    """
    found = {
        code
        for code, patterns in BOOK_SIGNATURES.items()
        for text in texts
        if any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in patterns)
    }
    return next(iter(found)) if len(found) == 1 else None
