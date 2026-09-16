"""Conversion between ESPN's week numbering and our internal numbering.

ESPN splits the calendar into season types: 1 = preseason (weeks 1-4, where
week 1 is the Hall of Fame game), 2 = regular season (weeks 1-18), and
3 = postseason (weeks 1-5, where week 4 is the Pro Bowl and 5 is the
Super Bowl).

We flatten those into a single ordered integer so games sort chronologically
with a plain ORDER BY week:

    -4        Hall of Fame game
    -3 .. -1  Preseason weeks 1-3
     0        never used
     1 .. 18  Regular season
    19 .. 23  Wild Card, Divisional, Conference, Pro Bowl, Super Bowl
"""

PRESEASON_OFFSET = 5
POSTSEASON_OFFSET = 18

# The Super Bowl is ESPN postseason week 5, and it is the last week of the
# season: nothing is scheduled after it, so it is the only point at which the
# season may legitimately roll over.
SUPER_BOWL_WEEK = POSTSEASON_OFFSET + 5

# The full range of internal weeks, Hall of Fame game through Super Bowl.
# Week 0 is inside the range but never used.
MIN_WEEK = -4
MAX_WEEK = SUPER_BOWL_WEEK

PHASE_PRESEASON = "preseason"
PHASE_REGULAR = "regular"

_LABELS = {-4: "HOF", 19: "WC", 20: "DIV", 21: "CONF", 22: "PB", 23: "SB"}

_TITLES = {
    -4: "Hall of Fame Game",
    19: "Wild Card Round",
    20: "Divisional Round",
    21: "Conference Championships",
    22: "Pro Bowl",
    23: "Super Bowl",
}


def espn_to_internal(espn_week: int, season_type: int) -> int:
    """Map an ESPN (week, season_type) pair to our internal week number."""
    if season_type == 1:
        return espn_week - PRESEASON_OFFSET
    if season_type == 3:
        return espn_week + POSTSEASON_OFFSET
    return espn_week


def internal_to_espn(week: int) -> tuple[int, int]:
    """Inverse of espn_to_internal. Returns (espn_week, season_type)."""
    if week < 0:
        return (week + PRESEASON_OFFSET, 1)
    if week > POSTSEASON_OFFSET:
        return (week - POSTSEASON_OFFSET, 3)
    return (week, 2)


def season_type_for(week: int) -> int:
    """The ESPN season type an internal week belongs to."""
    return internal_to_espn(week)[1]


def is_preseason(week: int) -> bool:
    return week < 0


def playable_week(week: int) -> int:
    """The league starts at Week 1. Preseason pointers land there."""
    return week if week >= 1 else 1


def phase_for(week: int) -> str:
    """Which scoring phase an internal week belongs to."""
    return PHASE_PRESEASON if is_preseason(week) else PHASE_REGULAR


def week_label(week: int) -> str:
    """Short label for the week navigation."""
    if week in _LABELS:
        return _LABELS[week]
    if week < 0:
        return f"PRE {week + 4}"
    return f"Wk {week}"


def next_week(week: int) -> int | None:
    """The week that follows `week`, or None after the Super Bowl.

    Skips 0, which is never used: preseason week 3 (-1) is followed by
    regular-season Week 1.
    """
    if week >= MAX_WEEK:
        return None
    nxt = week + 1
    return 1 if nxt == 0 else nxt


def upcoming_weeks(week: int, count: int) -> list[int]:
    """The next `count` weeks after `week`, in order, stopping at the season's
    end.

    Syncing only one week ahead is enough for someone who opens the app every
    Sunday, and not enough for anyone else: a family that sits down once a
    fortnight, or on the Tuesday after a slate goes final, finds the week they
    want to pick missing and has nothing to click. Pulling a couple of weeks
    ahead costs one extra ESPN request per sync and keeps the next two slates
    on the board at all times.
    """
    weeks = []
    nxt = week
    for _ in range(count):
        nxt = next_week(nxt)
        if nxt is None:
            break
        weeks.append(nxt)
    return weeks


def week_name(week: int) -> str:
    """Plain name for a week, for use inside a sentence.

    week_title appends "Matchups" for regular weeks, which reads fine as a
    heading but not in prose -- "No games scheduled for Week 5 Matchups."
    """
    if week in _TITLES:
        return _TITLES[week]
    if week < 0:
        return f"Preseason Week {week + 4}"
    return f"Week {week}"


def week_title(week: int) -> str:
    """Long label for the games section heading."""
    if week in _TITLES:
        return _TITLES[week]
    if week < 0:
        return f"Preseason Week {week + 4}"
    return f"Week {week} Matchups"


# Display grouping for the week navigation. Deliberately three groups where
# the *scoring* phases above are two: the postseason scores on the regular
# board (phase_for(19) == PHASE_REGULAR) but it is its own stretch of the
# calendar, and a nav that ran "Wk 18 WC DIV" with no break reads as though
# the Wild Card round were Week 19.
GROUP_PRESEASON = "Preseason"
GROUP_REGULAR = "Regular Season"
GROUP_POSTSEASON = "Postseason"

NAV_GROUPS = (GROUP_PRESEASON, GROUP_REGULAR, GROUP_POSTSEASON)


def nav_group(week: int) -> str:
    """Which navigation group a week is displayed under."""
    if week < 0:
        return GROUP_PRESEASON
    if week > POSTSEASON_OFFSET:
        return GROUP_POSTSEASON
    return GROUP_REGULAR


def group_weeks(weeks) -> list[tuple[str, list[int]]]:
    """Bucket weeks into (group name, weeks) pairs for the week navigation.

    Groups come back in calendar order and empty ones are dropped, so a
    season that has only ever synced the regular season renders one
    unlabelled-looking run rather than two empty headings.
    """
    buckets: dict[str, list[int]] = {name: [] for name in NAV_GROUPS}
    for week in sorted(weeks):
        if week < 1:
            continue
        buckets[nav_group(week)].append(week)
    return [(name, buckets[name]) for name in NAV_GROUPS if buckets[name]]
