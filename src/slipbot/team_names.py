"""College team naming: the sheet writes school then mascot ("rice owls").

Sportsbooks print college teams as "Georgia Tech Yellow Jackets", one
screenshot may say only "Yellow Jackets" or only "Georgia Tech", and older
sheet rows say just "georgia tech". Writing uses `full_college_names`;
duplicate matching reduces every reading to the school with
`canonical_college_names`, so old and new rows compare equal.

Pro franchise names are shortened before this runs ("Carolina Panthers" ->
"panthers"), so mascots shared with pro teams are only removed when the
school name is printed with them.
"""

from __future__ import annotations

import re
from functools import lru_cache

# School -> mascots printed after it. Pairs are replaced only when both words
# appear together, so "panthers" alone stays the NFL/NHL team.
_SCHOOL_MASCOTS: dict[str, tuple[str, ...]] = {
    "air force": ("falcons",),
    "akron": ("zips",),
    "alabama": ("crimson tide",),
    "appalachian state": ("mountaineers",),
    "arizona": ("wildcats",),
    "arizona state": ("sun devils",),
    "arkansas": ("razorbacks",),
    "arkansas state": ("red wolves",),
    "army": ("black knights",),
    "auburn": ("tigers",),
    "ball state": ("cardinals",),
    "baylor": ("bears",),
    "boise state": ("broncos",),
    "boston college": ("eagles",),
    "bowling green": ("falcons",),
    "buffalo": ("bulls",),
    "byu": ("cougars",),
    "california": ("golden bears",),
    "central michigan": ("chippewas",),
    "charlotte": ("49ers",),
    "cincinnati": ("bearcats",),
    "clemson": ("tigers",),
    "coastal carolina": ("chanticleers",),
    "colorado": ("buffaloes",),
    "colorado state": ("rams",),
    "connecticut": ("huskies",),
    "delaware": ("blue hens",),
    "duke": ("blue devils",),
    "east carolina": ("pirates",),
    "eastern michigan": ("eagles",),
    "florida": ("gators",),
    "florida atlantic": ("owls",),
    "florida international": ("panthers",),
    "florida state": ("seminoles",),
    "fresno state": ("bulldogs",),
    "georgia": ("bulldogs",),
    "georgia southern": ("eagles",),
    "georgia state": ("panthers",),
    "georgia tech": ("yellow jackets",),
    "hawaii": ("rainbow warriors",),
    "houston": ("cougars",),
    "illinois": ("fighting illini", "illini"),
    "indiana": ("hoosiers",),
    "iowa": ("hawkeyes",),
    "iowa state": ("cyclones",),
    "james madison": ("dukes",),
    "kansas": ("jayhawks",),
    "kansas state": ("wildcats",),
    "kennesaw state": ("owls",),
    "kent state": ("golden flashes",),
    "kentucky": ("wildcats",),
    "liberty": ("flames",),
    "louisiana": ("ragin cajuns", "ragin' cajuns"),
    "louisiana tech": ("bulldogs",),
    "louisiana-monroe": ("warhawks",),
    "louisville": ("cardinals",),
    "lsu": ("tigers",),
    "marshall": ("thundering herd",),
    "maryland": ("terrapins", "terps"),
    "massachusetts": ("minutemen",),
    "memphis": ("tigers",),
    "miami": ("hurricanes",),
    "miami (oh)": ("redhawks",),
    "michigan": ("wolverines",),
    "michigan state": ("spartans",),
    "middle tennessee": ("blue raiders",),
    "minnesota": ("golden gophers", "gophers"),
    "mississippi state": ("bulldogs",),
    "missouri": ("tigers",),
    "missouri state": ("bears",),
    "navy": ("midshipmen",),
    "nc state": ("wolfpack",),
    "nebraska": ("cornhuskers", "huskers"),
    "nevada": ("wolf pack",),
    "new mexico": ("lobos",),
    "new mexico state": ("aggies",),
    "north carolina": ("tar heels",),
    "north texas": ("mean green",),
    "northern illinois": ("huskies",),
    "northwestern": ("wildcats",),
    "notre dame": ("fighting irish",),
    "ohio": ("bobcats",),
    "ohio state": ("buckeyes",),
    "oklahoma": ("sooners",),
    "oklahoma state": ("cowboys",),
    "old dominion": ("monarchs",),
    "ole miss": ("rebels",),
    "oregon": ("ducks",),
    "oregon state": ("beavers",),
    "penn state": ("nittany lions",),
    "pittsburgh": ("panthers",),
    "purdue": ("boilermakers",),
    "rice": ("owls",),
    "rutgers": ("scarlet knights",),
    "san diego state": ("aztecs",),
    "sam houston": ("bearkats",),
    "san jose state": ("spartans",),
    "smu": ("mustangs",),
    "south alabama": ("jaguars",),
    "south carolina": ("gamecocks",),
    "south florida": ("bulls",),
    "southern miss": ("golden eagles",),
    "stanford": ("cardinal",),
    "syracuse": ("orange",),
    "tcu": ("horned frogs",),
    "temple": ("owls",),
    "tennessee": ("volunteers", "vols"),
    "texas": ("longhorns",),
    "texas a&m": ("aggies",),
    "texas state": ("bobcats",),
    "texas tech": ("red raiders",),
    "toledo": ("rockets",),
    "troy": ("trojans",),
    "tulane": ("green wave",),
    "tulsa": ("golden hurricane",),
    "uab": ("blazers",),
    "ucf": ("knights",),
    "ucla": ("bruins",),
    "unlv": ("rebels",),
    "usc": ("trojans",),
    "utah": ("utes",),
    "utah state": ("aggies",),
    "utep": ("miners",),
    "utsa": ("roadrunners",),
    "vanderbilt": ("commodores",),
    "virginia": ("cavaliers",),
    "virginia tech": ("hokies",),
    "wake forest": ("demon deacons",),
    "washington": ("huskies",),
    "washington state": ("cougars",),
    "west virginia": ("mountaineers",),
    "western kentucky": ("hilltoppers",),
    "western michigan": ("broncos",),
    "wisconsin": ("badgers",),
    "wyoming": ("cowboys",),
}

# Short names the sportsbooks and the sheet both use for a school.
_SCHOOL_ALIASES: dict[str, str] = {
    "pitt": "pittsburgh",
    "umass": "massachusetts",
    "uconn": "connecticut",
    "kansas st": "kansas state",
    "ohio st": "ohio state",
    "michigan st": "michigan state",
    "penn st": "penn state",
    "florida st": "florida state",
    "iowa st": "iowa state",
    "oklahoma st": "oklahoma state",
    "oregon st": "oregon state",
    "arizona st": "arizona state",
    "mississippi st": "mississippi state",
    "washington st": "washington state",
    "boise st": "boise state",
    "san diego st": "san diego state",
    "georgia st": "georgia state",
    "nc st": "nc state",
    "north carolina state": "nc state",
    "texas a & m": "texas a&m",
    "mississippi": "ole miss",
    "miami fl": "miami",
    "miami (fl)": "miami",
    "ul monroe": "louisiana-monroe",
    "ulm": "louisiana-monroe",
    "fau": "florida atlantic",
    "fiu": "florida international",
    "usf": "south florida",
    "sam houston state": "sam houston",
}

_PRO_NICKNAMES = {
    # Mascots that are also pro team nicknames never stand alone for a school.
    "falcons", "cardinals", "bears", "broncos", "eagles", "bulls", "cougars", "49ers",
    "rams", "panthers", "pirates", "huskies", "bulldogs", "tigers", "wildcats",
    "hurricanes", "ducks", "bruins", "cowboys", "jaguars", "rockets", "kings", "knights",
    "rebels", "aggies", "owls", "spartans", "trojans", "mountaineers", "bobcats",
    "cavaliers", "orange", "cardinal", "flames", "dukes", "blazers", "golden eagles",
    "terps", "vols", "illini", "huskers", "gophers",
}


def _mascot_counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    for mascots in _SCHOOL_MASCOTS.values():
        for mascot in mascots:
            counts[mascot] = counts.get(mascot, 0) + 1
    return counts


_COUNTS = _mascot_counts()
# Mascots that name exactly one school and no pro team: "yellow jackets".
_LONE_MASCOTS: dict[str, str] = {
    mascot: school
    for school, mascots in _SCHOOL_MASCOTS.items()
    for mascot in mascots
    if _COUNTS[mascot] == 1 and mascot not in _PRO_NICKNAMES
}
# "school mascot" pairs and aliases ("kansas st").
_TARGETS: dict[str, str] = {
    **_SCHOOL_ALIASES,
    **_LONE_MASCOTS,
    **{
        f"{school} {mascot}": school
        for school, mascots in _SCHOOL_MASCOTS.items()
        for mascot in mascots
    },
}
# One alternation, longest names first, so "kansas state wildcats" wins over
# "kansas" and nothing is replaced twice.
_PATTERN = re.compile(
    r"(?<![\w&])(?:"
    + "|".join(re.escape(name) for name in sorted(_TARGETS, key=len, reverse=True))
    + r")(?![\w&])"
)
# Words that may sit right before a team without being part of its name.
_LEAD_INS = {"ml", "o", "u", "v", "vs", "at", "and", "&"}


def _replacement(match: re.Match[str], lone_mascots: bool) -> str:
    name = match[0]
    if name in _LONE_MASCOTS:
        # A mascot alone only names its school when nothing else names the
        # team: "jacksonville state gamecocks" is not south carolina.
        before = match.string[:match.start()].rstrip()
        previous = re.split(r"[\s/,|]+", before)[-1] if before else ""
        if not lone_mascots or (previous and re.fullmatch(r"[a-z'.&-]+", previous)
                                and previous not in _LEAD_INS):
            return name
    return _TARGETS[name]


@lru_cache(maxsize=4096)
def canonical_college_names(selection: str, *, lone_mascots: bool = True) -> str:
    """Replace college mascots and aliases with the school name (lowercase input).

    `lone_mascots=False` only rewrites "school mascot" pairs and aliases.
    """
    return _PATTERN.sub(lambda match: _replacement(match, lone_mascots), selection)


def _full_name(school: str) -> str:
    return f"{school} {_SCHOOL_MASCOTS[school][0]}"


# Every way a school is printed -> "school mascot", for writing.
_FULL_TARGETS: dict[str, str] = {
    **{name: _full_name(school) for name, school in _TARGETS.items()},
    **{
        f"{alias} {mascot}": _full_name(school)
        for alias, school in _SCHOOL_ALIASES.items()
        for mascot in _SCHOOL_MASCOTS[school]
    },
    **{school: _full_name(school) for school in _SCHOOL_MASCOTS},
}
_FULL_PATTERN = re.compile(
    r"(?<![\w&])(?:"
    + "|".join(re.escape(name) for name in sorted(_FULL_TARGETS, key=len, reverse=True))
    + r")(?![\w&])"
)


def _full_replacement(match: re.Match[str], ambiguous: frozenset[str]) -> str:
    name = match[0]
    full = _FULL_TARGETS[name]
    if name == full:
        return name
    if name in _LONE_MASCOTS or name in _SCHOOL_MASCOTS or name in _SCHOOL_ALIASES:
        # A bare school or mascot is only a team on its own: "south carolina
        # state" and "jacksonville state gamecocks" are other schools, "kansas
        # city" is a pro city, and "houston" alone may be the Texans or Astros.
        before = match.string[:match.start()].rstrip()
        previous = re.split(r"[\s/,|]+", before)[-1] if before else ""
        after = match.string[match.end():]
        if ((previous and re.fullmatch(r"[a-z'.&-]+", previous)
             and previous not in _LEAD_INS)
                or re.match(r"\s+[a-z]", after)
                or name in ambiguous):
            return name
    return full


@lru_cache(maxsize=4096)
def full_college_names(selection: str) -> str:
    """Write college teams as school then mascot: "ml rice" -> "ml rice owls".

    A bare school that is also a pro city or nickname ("houston", "liberty")
    is left alone; printed with its mascot it is written in full.
    """
    return _FULL_PATTERN.sub(lambda match: _full_replacement(match, _AMBIGUOUS_SCHOOLS),
                             selection)


# Sportsbook screenshots commonly use full franchise names, while the wager sheet
# intentionally keeps only the recognizable team name. Longest names are replaced
# first so multiword names (for example, "red sox") remain intact.
_FRANCHISE_SHORT_NAMES = {
    # MLB
    "arizona diamondbacks": "diamondbacks",
    "athletics": "athletics",
    "atlanta braves": "braves",
    "baltimore orioles": "orioles",
    "boston red sox": "red sox",
    "chicago cubs": "cubs",
    "chicago white sox": "white sox",
    "cincinnati reds": "reds",
    "cleveland guardians": "guardians",
    "colorado rockies": "rockies",
    "detroit tigers": "tigers",
    "houston astros": "astros",
    "kansas city royals": "royals",
    "los angeles angels": "angels",
    "los angeles dodgers": "dodgers",
    "miami marlins": "marlins",
    "milwaukee brewers": "brewers",
    "minnesota twins": "twins",
    "new york mets": "mets",
    "new york yankees": "yankees",
    "philadelphia phillies": "phillies",
    "pittsburgh pirates": "pirates",
    "san diego padres": "padres",
    "san francisco giants": "giants",
    "seattle mariners": "mariners",
    "st louis cardinals": "cardinals",
    "st. louis cardinals": "cardinals",
    "tampa bay rays": "rays",
    "texas rangers": "rangers",
    "toronto blue jays": "blue jays",
    "washington nationals": "nationals",
    # NFL
    "arizona cardinals": "cardinals",
    "atlanta falcons": "falcons",
    "baltimore ravens": "ravens",
    "buffalo bills": "bills",
    "carolina panthers": "panthers",
    "chicago bears": "bears",
    "cincinnati bengals": "bengals",
    "cleveland browns": "browns",
    "dallas cowboys": "cowboys",
    "denver broncos": "broncos",
    "detroit lions": "lions",
    "green bay packers": "packers",
    "houston texans": "texans",
    "indianapolis colts": "colts",
    "jacksonville jaguars": "jaguars",
    "kansas city chiefs": "chiefs",
    "las vegas raiders": "raiders",
    "los angeles chargers": "chargers",
    "los angeles rams": "rams",
    "miami dolphins": "dolphins",
    "minnesota vikings": "vikings",
    "new england patriots": "patriots",
    "new orleans saints": "saints",
    "new york giants": "giants",
    "new york jets": "jets",
    "philadelphia eagles": "eagles",
    "pittsburgh steelers": "steelers",
    "san francisco 49ers": "49ers",
    "seattle seahawks": "seahawks",
    "tampa bay buccaneers": "buccaneers",
    "tennessee titans": "titans",
    "washington commanders": "commanders",
    # Common NBA, NHL, WNBA, and MLS names seen in wager sheets.
    "atlanta hawks": "hawks",
    "boston celtics": "celtics",
    "brooklyn nets": "nets",
    "charlotte hornets": "hornets",
    "chicago bulls": "bulls",
    "cleveland cavaliers": "cavaliers",
    "dallas mavericks": "mavericks",
    "denver nuggets": "nuggets",
    "detroit pistons": "pistons",
    "golden state warriors": "warriors",
    "houston rockets": "rockets",
    "indiana pacers": "pacers",
    "los angeles clippers": "clippers",
    "los angeles lakers": "lakers",
    "memphis grizzlies": "grizzlies",
    "miami heat": "heat",
    "milwaukee bucks": "bucks",
    "minnesota timberwolves": "timberwolves",
    "new orleans pelicans": "pelicans",
    "new york knicks": "knicks",
    "oklahoma city thunder": "thunder",
    "orlando magic": "magic",
    "philadelphia 76ers": "76ers",
    "phoenix suns": "suns",
    "portland trail blazers": "trail blazers",
    "sacramento kings": "kings",
    "san antonio spurs": "spurs",
    "toronto raptors": "raptors",
    "utah jazz": "jazz",
    "washington wizards": "wizards",
    "anaheim ducks": "ducks",
    "boston bruins": "bruins",
    "buffalo sabres": "sabres",
    "carolina hurricanes": "hurricanes",
    "chicago blackhawks": "blackhawks",
    "colorado avalanche": "avalanche",
    "columbus blue jackets": "blue jackets",
    "dallas stars": "stars",
    "detroit red wings": "red wings",
    "edmonton oilers": "oilers",
    "florida panthers": "panthers",
    "los angeles kings": "kings",
    "minnesota wild": "wild",
    "montreal canadiens": "canadiens",
    "nashville predators": "predators",
    "new jersey devils": "devils",
    "new york islanders": "islanders",
    "new york rangers": "rangers",
    "ottawa senators": "senators",
    "philadelphia flyers": "flyers",
    "pittsburgh penguins": "penguins",
    "san jose sharks": "sharks",
    "seattle kraken": "kraken",
    "st louis blues": "blues",
    "st. louis blues": "blues",
    "tampa bay lightning": "lightning",
    "toronto maple leafs": "maple leafs",
    "utah mammoth": "mammoth",
    "vancouver canucks": "canucks",
    "vegas golden knights": "golden knights",
    "washington capitals": "capitals",
    "winnipeg jets": "jets",
    "atlanta dream": "dream",
    "chicago sky": "sky",
    "connecticut sun": "sun",
    "dallas wings": "wings",
    "golden state valkyries": "valkyries",
    "indiana fever": "fever",
    "las vegas aces": "aces",
    "los angeles sparks": "sparks",
    "minnesota lynx": "lynx",
    "new york liberty": "liberty",
    "phoenix mercury": "mercury",
    "seattle storm": "storm",
    "toronto tempo": "tempo",
    "washington mystics": "mystics",
    "vancouver whitecaps": "whitecaps",
}


def shorten_franchise_names(selection: str) -> str:
    """"Carolina Hurricanes" -> "hurricanes": the sheet keeps only the team name."""
    result = selection
    for full_name, short_name in sorted(
        _FRANCHISE_SHORT_NAMES.items(), key=lambda item: len(item[0]), reverse=True
    ):
        result = re.sub(
            rf"(?<![\w]){re.escape(full_name)}(?![\w])",
            short_name,
            result,
            flags=re.IGNORECASE,
        )
    return result


def _city(full_name: str, nickname: str) -> str | None:
    if not full_name.endswith(" " + nickname):
        return None
    return full_name[: -len(nickname) - 1].replace(".", "").strip() or None


def _pro_cities() -> dict[str, frozenset[str]]:
    cities: dict[str, set[str]] = {}
    for full_name, nickname in _FRANCHISE_SHORT_NAMES.items():
        city = _city(full_name, nickname)
        if city:
            cities.setdefault(city, set()).add(nickname)
    return {city: frozenset(names) for city, names in cities.items()}


# "carolina" -> {"panthers", "hurricanes"}: books sometimes print only the city.
PRO_CITY_NICKNAMES = _pro_cities()


# Schools that, printed alone, could be a pro team instead.
_AMBIGUOUS_SCHOOLS = frozenset(
    school for school in _SCHOOL_MASCOTS
    if school in PRO_CITY_NICKNAMES or school in _FRANCHISE_SHORT_NAMES.values()
)

# Every bare name the sheet treats as a team: a leg that is only one of these
# is a moneyline and is written "ml <team>".
KNOWN_TEAM_NAMES = frozenset(
    {*_FRANCHISE_SHORT_NAMES.values(), *PRO_CITY_NICKNAMES, *_SCHOOL_MASCOTS,
     *_SCHOOL_ALIASES.values(), *map(_full_name, _SCHOOL_MASCOTS)}
)


def team_names_for(team: str) -> frozenset[str]:
    """The nicknames a printed pro team name can stand for (itself if not a city)."""
    return PRO_CITY_NICKNAMES.get(team.strip(), frozenset({team.strip()}))
