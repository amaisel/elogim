"""ESPN API client for fetching NFL schedules and live scores."""

import logging
import os
import time
from datetime import datetime

import requests

from elogim.weeks import internal_to_espn

log = logging.getLogger(__name__)


class EspnUnavailable(Exception):
    """ESPN could not be reached, so we know nothing about the slate.

    Distinct from ESPN answering with an empty slate, which is a fact. This
    exists because the two used to be the same value: a failed fetch returned
    None, fetch_week turned that into [], and a sync that reached nothing
    reported success having written nothing. Callers must now choose what to
    do about not knowing, and none of them may choose to invent an answer.
    """

MAX_RETRIES = 3
RETRY_DELAY = 2  # seconds

# Identify ourselves honestly. This is courtesy, not a fix for anything: the
# intermittent 403s from this endpoint are Akamai rate-limiting or a WAF rule
# at ESPN's edge, and they happen whatever we send.
#
# **Do not put a browser User-Agent here.** It is the obvious move when you
# see a 403 and it is actively wrong -- ESPN's edge serves the plain clients
# and blocks the browser impersonation. Measured against the live endpoint on
# 2026-09-16, same URL and params, one run apart:
#
#     200  requests' own default
#     200  python-requests/2.34.2, sent explicitly
#     200  elogim/0.1 (+github url)      <- what we send
#     200  curl/8.5.0
#     403  Mozilla/5.0 ... Chrome/153    <- AkamaiGHost, "Access Denied"
#
# So a browser string converts an intermittent failure into a permanent one.
# tests/test_espn_client.py pins this so the mistake cannot be re-made.
USER_AGENT = os.environ.get(
    "ELOGIM_ESPN_USER_AGENT",
    "elogim/0.1 (+https://github.com/amaisel/elogim)",
)
HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json"}

SCOREBOARD_URL = (
    "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
)

# ESPN uses WSH; we use WAS
ESPN_TEAM_MAP = {"WSH": "WAS"}
IGNORED_TEAMS = {"AFC", "NFC"}


def _map_team(abbr: str) -> str | None:
    if abbr in IGNORED_TEAMS:
        return None
    return ESPN_TEAM_MAP.get(abbr, abbr)


def _fetch_with_retry(params: dict, timeout: int = 15) -> dict:
    """Fetch from ESPN, retrying transient failures.

    Raises EspnUnavailable once the retries are spent. It deliberately does
    not return a sentinel: every historical caller that could receive one
    went on to treat "we could not ask" as "the answer is nothing".
    """
    last = None
    for attempt in range(MAX_RETRIES):
        try:
            resp = requests.get(
                SCOREBOARD_URL, params=params, headers=HEADERS, timeout=timeout
            )
            resp.raise_for_status()
            return resp.json()
        except (requests.RequestException, ValueError) as e:
            # ValueError covers a 200 whose body is not JSON, which is what
            # an edge block page looks like: raise_for_status is happy and
            # .json() is not. Without it that escaped as a bare ValueError,
            # past every caller that handles EspnUnavailable, and answered
            # 500 from a route that is meant never to.
            last = e
            log.warning("ESPN API attempt %d/%d failed: %s", attempt + 1, MAX_RETRIES, e)
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY * (attempt + 1))
    log.error("ESPN API failed after %d retries", MAX_RETRIES)
    raise EspnUnavailable(f"ESPN unreachable after {MAX_RETRIES} attempts: {last}")


def _live_state(event: dict, comp: dict) -> dict | None:
    """The in-progress detail ESPN carries alongside the score.

    Returns None for any game that is not being played right now. A scheduled
    game has nothing to say, and a finished one says it with its score -- only
    a game in progress has a clock worth reading. Keeping the None explicit is
    what lets sync_scores clear the stored row at the moment a game goes final,
    so no card is ever left wearing a frozen clock.

    Everything here is read defensively. `status` is always present, but
    `situation` is not: it is absent before the first snap, through halftime,
    and on any game ESPN has no play-by-play for (preseason games regularly
    have none). A missing field means we simply do not show that chip.
    """
    status = event.get("status") or {}
    state = ((status.get("type") or {}).get("state") or "").lower()
    if state != "in":
        return None

    # `possession` is a team ID, not an abbreviation, so it has to be resolved
    # against this event's own competitors -- which saves us keeping a global
    # ESPN-ID-to-team map in sync with theirs.
    situation = comp.get("situation") or {}
    possession = None
    holder = situation.get("possession")
    if holder is not None:
        for c in comp.get("competitors", []):
            if str(c.get("id")) == str(holder):
                possession = _map_team((c.get("team") or {}).get("abbreviation", ""))
                break

    return {
        "period": status.get("period"),
        "clock": status.get("clock"),
        "display_clock": status.get("displayClock"),
        # "3:28 - 3rd", or "Halftime" -- ESPN's own phrasing, which already
        # covers the states a clock cannot ("End of 3rd", "Halftime", a delay).
        "detail": (status.get("type") or {}).get("shortDetail"),
        "down_distance": situation.get("downDistanceText"),
        "possession": possession,
        "is_red_zone": bool(situation.get("isRedZone", False)),
    }


def fetch_week(
    season: int, week: int, season_type: int = 2, timeout: int = 15
) -> list[dict]:
    """
    Fetch games for a given NFL week from ESPN's scoreboard API.

    Args:
        season: NFL season year (e.g. 2025)
        week: Week number in ESPN's OWN numbering, which restarts at 1 for
            each season type (1-4 preseason, 1-18 regular, 1-5 postseason).
            This is NOT our internal week number — convert first with
            elogim.weeks.internal_to_espn.
        season_type: 1=preseason, 2=regular, 3=postseason
        timeout: Request timeout in seconds

    Returns list of game dicts with keys:
        espn_id, home_team, away_team, home_score, away_score,
        kickoff, status, neutral, season_type, live

    `live` is the in-progress detail (clock, down and distance, possession)
    for a game being played right now, and None for every other game -- see
    _live_state.
    """
    params = {"seasontype": season_type, "week": week, "dates": season}
    data = _fetch_with_retry(params, timeout)

    games = []
    for event in data.get("events", []):
        comp = event["competitions"][0]
        competitors = {
            c["homeAway"]: c for c in comp["competitors"]
        }

        home_abbr = _map_team(competitors["home"]["team"]["abbreviation"])
        away_abbr = _map_team(competitors["away"]["team"]["abbreviation"])
        if home_abbr is None or away_abbr is None:
            continue

        status_name = event["status"]["type"]["name"]
        state = ((event["status"].get("type") or {}).get("state") or "").lower()

        # ESPN sends `score: "0"` for a game it has not played, not a null --
        # measured across every event of the 2026 season, all 31 unplayed ones
        # carry "0". So a score may only be read from a game that has actually
        # started, which is what `state == "in"` and STATUS_FINAL mean.
        #
        # Testing for STATUS_SCHEDULED alone was enough while the card asked
        # `completed` before showing a score: a postponed game stored 0-0 and
        # nobody ever saw it. Now that the card asks has_score, that stored
        # 0-0 renders as a real score on a game nobody played.
        home_score = None
        away_score = None
        if state == "in" or status_name == "STATUS_FINAL":
            home_score = int(competitors["home"].get("score", 0))
            away_score = int(competitors["away"].get("score", 0))

        games.append(
            {
                "espn_id": str(event["id"]),
                "home_team": home_abbr,
                "away_team": away_abbr,
                "home_score": home_score,
                "away_score": away_score,
                "kickoff": event["date"],
                "status": status_name,
                "neutral": bool(comp.get("neutralSite", False)),
                "season_type": season_type,
                "live": _live_state(event, comp),
            }
        )

    return games


def sync_week(db, season: int, week: int) -> dict:
    """
    Sync a week's games from ESPN into the database.
    Inserts new games and updates scores for completed ones.

    Args:
        week: OUR INTERNAL week number (see elogim.weeks), i.e.
            -4 Hall of Fame game, -3..-1 preseason weeks 1-3, 0 unused,
            1-18 regular season, 19-23 postseason (19 Wild Card, 20
            Divisional, 21 Conference, 22 Pro Bowl, 23 Super Bowl).
            It is stored verbatim in games.week; the ESPN week and season
            type used for the request are derived from it.
    Returns summary dict with counts of inserted, updated, completed games.
    """
    from elogim.data import record_live_state

    espn_week, season_type = internal_to_espn(week)
    espn_games = fetch_week(season, espn_week, season_type)
    inserted = 0
    updated = 0
    completed = 0

    for g in espn_games:
        existing = db.execute(
            "SELECT id, completed FROM games WHERE espn_id = ?", (g["espn_id"],)
        ).fetchone()

        if existing is None:
            db.execute(
                """INSERT INTO games
                   (season, week, home_team, away_team, home_score, away_score,
                    completed, espn_id, kickoff, season_type, neutral)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    season,
                    week,
                    g["home_team"],
                    g["away_team"],
                    g["home_score"],
                    g["away_score"],
                    1 if g["status"] == "STATUS_FINAL" else 0,
                    g["espn_id"],
                    g["kickoff"],
                    g["season_type"],
                    1 if g["neutral"] else 0,
                ),
            )
            inserted += 1
            if g["status"] == "STATUS_FINAL":
                completed += 1
            # The row was just created, so its id has to be read back before
            # the live state can point at it.
            row = db.execute(
                "SELECT id FROM games WHERE espn_id = ?", (g["espn_id"],)
            ).fetchone()
            game_id = row["id"] if row else None
        else:
            game_id = existing["id"]
            if not existing["completed"] and g["status"] == "STATUS_FINAL":
                completed += 1

            db.execute(
                """UPDATE games
                   SET home_score = ?, away_score = ?,
                       completed = ?, kickoff = ?
                   WHERE espn_id = ?""",
                (
                    g["home_score"],
                    g["away_score"],
                    1 if g["status"] == "STATUS_FINAL" else 0,
                    g["kickoff"],
                    g["espn_id"],
                ),
            )
            updated += 1

        if game_id is not None:
            record_live_state(db, game_id, g.get("live"))

    db.commit()
    return {"inserted": inserted, "updated": updated, "completed": completed}


def sync_scores(db, season: int, week: int) -> int:
    """
    Lightweight score-only sync for polling during game day.
    Only updates scores and completion status for existing games.

    Args:
        week: OUR INTERNAL week number (see elogim.weeks), i.e.
            -4 Hall of Fame game, -3..-1 preseason weeks 1-3, 0 unused,
            1-18 regular season, 19-23 postseason (19 Wild Card, 20
            Divisional, 21 Conference, 22 Pro Bowl, 23 Super Bowl).

    Returns count of newly completed games.
    """
    espn_week, season_type = internal_to_espn(week)
    espn_games = fetch_week(season, espn_week, season_type)
    newly_completed = 0

    from elogim.data import record_live_state, snapshot_pregame_line

    for g in espn_games:
        existing = db.execute(
            "SELECT id, completed, home_team, away_team, neutral, pregame_home_prob "
            "FROM games WHERE espn_id = ?",
            (g["espn_id"],),
        ).fetchone()
        if existing is None or existing["completed"]:
            continue

        is_final = g["status"] == "STATUS_FINAL"
        if is_final:
            # The moment a game stops being a forecast, freeze the forecast.
            # This is the only place preseason games are ever marked final --
            # they skip the rating update, so no later path would catch them,
            # and without this their card would drift all season on other
            # teams' results. For regular-season games it also beats
            # snapshotting inside the apply loop: every game in the week gets
            # the ratings the week started with, rather than ratings already
            # carrying the earlier games on the same slate.
            snapshot_pregame_line(db, existing)
        db.execute(
            "UPDATE games SET home_score = ?, away_score = ?, completed = ? WHERE espn_id = ?",
            (g["home_score"], g["away_score"], 1 if is_final else 0, g["espn_id"]),
        )
        # After the score write, and unconditional: for a game in progress this
        # is the clock the card shows, and for one that has just gone final it
        # is the DELETE that takes the clock back off.
        record_live_state(db, existing["id"], g.get("live"))
        if is_final:
            newly_completed += 1

    db.commit()
    return newly_completed


def get_current_nfl_week(timeout: int = 10) -> tuple[int, int, int]:
    """
    Query ESPN for the current NFL season, week, and season type.
    Returns (season, week, season_type).

    Raises EspnUnavailable rather than guessing. This used to fall back to
    (this calendar year, week 1, regular season), which is wrong in two ways
    that only show up when ESPN is down: callers write the result back with
    set_current_season_week, so an outage in week 10 silently repointed the
    whole app at week 1, and the calendar year is the wrong season from
    January until the following September.
    """
    data = _fetch_with_retry({}, timeout)
    season_info = data.get("season", {})
    week_info = data.get("week", {})
    return (
        season_info.get("year", datetime.now().year),
        week_info.get("number", 1),
        season_info.get("type", 2),
    )
