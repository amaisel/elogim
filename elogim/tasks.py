"""
Background task scheduler for auto-updating scores from ESPN.

Polls ESPN in the background and, when a game completes, updates scores and
recalculates Elo ratings automatically.

The cadence follows the slate rather than the clock: every minute while a game
should be in progress, every five otherwise. Five minutes is fine for a
Wednesday and much too slow for a card someone is watching, and the fast
cadence costs nothing on the hosting that matters -- it does not keep the
instance awake (see DEPLOY.md: the external cron does that, and its windows
already cover every kickoff), it only asks ESPN more often inside the hours
they are playing.
"""

import logging
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from elogim.data import (
    get_db,
    init_db,
    parse_kickoff,
    set_current_season_week,
    set_setting,
    snapshot_pregame_line,
)
from elogim.elo import update_ratings

log = logging.getLogger(__name__)

scheduler = BackgroundScheduler(daemon=True)
POLL_JOB_ID = "poll_scores"
_started = False

# The two cadences, in seconds.
LIVE_POLL_SECONDS = 60
IDLE_POLL_SECONDS = 300

# How long after kickoff a game is still assumed to be on the clock. A game
# runs about three and a half hours; the rest is room for overtime and a
# weather delay. It is deliberately a bound rather than an open end: a game
# left un-final by a sync that never came back would otherwise pin the poller
# at one request a minute for the rest of the season.
GAME_WINDOW = timedelta(hours=4, minutes=15)


def weeks_in_progress(db, now: datetime | None = None) -> list[tuple[int, int]]:
    """(season, week) pairs that should have a game on the clock right now.

    Read from stored kickoffs, not from ESPN and not from the current-week
    pointer: this has to answer before the first live sync of a slate, when
    nothing has told us a game started yet, and it has to name the week the
    live games are actually in rather than the week the pointer happens to
    hold. Usually one pair; a list because a Saturday slate and a late
    postseason game are not worth assuming away.
    """
    now = now or datetime.now(timezone.utc)
    rows = db.execute(
        "SELECT season, week, kickoff FROM games "
        "WHERE completed = 0 AND kickoff IS NOT NULL"
    ).fetchall()

    pairs = []
    for row in rows:
        ko = parse_kickoff(row["kickoff"])
        if ko is None:
            continue
        if ko <= now <= ko + GAME_WINDOW:
            pair = (row["season"], row["week"])
            if pair not in pairs:
                pairs.append(pair)
    return pairs


def poll_interval_seconds(db, now: datetime | None = None) -> int:
    """How long until the next poll should run."""
    return LIVE_POLL_SECONDS if weeks_in_progress(db, now) else IDLE_POLL_SECONDS


def _retune(db) -> None:
    """Move the scheduled job onto the cadence the slate calls for.

    Silent when there is no running scheduler to retune -- a test or a script
    that calls poll_scores directly is not a misconfiguration.
    """
    wanted = poll_interval_seconds(db)
    job = scheduler.get_job(POLL_JOB_ID) if _started else None
    if job is None:
        return
    current = getattr(job.trigger, "interval", None)
    if current is not None and int(current.total_seconds()) == wanted:
        return
    try:
        scheduler.reschedule_job(POLL_JOB_ID, trigger="interval", seconds=wanted)
        log.info("Score poller now running every %d seconds", wanted)
    except Exception:
        log.exception("Could not retune the score poller")


def poll_scores() -> None:
    """Fetch current scores from ESPN and update completed games."""
    db = get_db()
    try:
        live = weeks_in_progress(db)
        reached = _poll_live_weeks(db, live) if live else _poll_whole_slate(db)
        # Only once ESPN actually answered. `last_score_sync` is what
        # _sync_if_stale reads to decide whether a page load should sync, so
        # stamping it after a poll that got nothing would suppress the retry
        # that exists precisely for when the poller is not working.
        if reached:
            set_setting(db, "last_score_sync", datetime.now(timezone.utc).isoformat())
        db.commit()
        _retune(db)
    except Exception:
        log.exception("Error during score poll")
    finally:
        db.close()


def _poll_live_weeks(db, live: list[tuple[int, int]]) -> bool:
    """Scores only, for the weeks with a game on the clock.

    Returns whether ESPN answered for at least one of them.

    Deliberately narrower than the five-minute poll below. Asking ESPN which
    week it is, and re-pulling the next two schedules, are both worth a request
    every five minutes and neither is worth one every minute: the week does not
    change mid-slate, and next week's schedule does not either. So this spends
    one request per live week and nothing else, which keeps the minute cadence
    costing about what the five-minute one used to.
    """
    from elogim.espn import EspnUnavailable, sync_scores

    reached = False
    for season, week in live:
        try:
            newly_completed = sync_scores(db, season, week)
        except EspnUnavailable as e:
            log.warning("Live poll skipped for week %d -- ESPN unreachable: %s", week, e)
            continue
        reached = True
        if newly_completed > 0:
            log.info("Live poll: %d games completed in week %d", newly_completed, week)
            _update_elo_for_week(db, season, week)
    return reached


def _poll_whole_slate(db) -> bool:
    """The between-games poll: ask ESPN where the season is, and catch up.

    Returns whether ESPN answered.
    """
    from elogim.espn import EspnUnavailable, get_current_nfl_week, sync_scores

    try:
        espn_season, espn_week, espn_st = get_current_nfl_week()
    except EspnUnavailable as e:
        # An ESPN outage is weather, not a bug in here. A traceback every
        # poll for hours buries the lines that do mean something.
        log.warning("Poll skipped -- ESPN unreachable: %s", e)
        return False
    except Exception:
        log.exception("Failed to get current NFL week from ESPN")
        return False

    from elogim.weeks import espn_to_internal

    if espn_st not in (1, 2, 3):
        return False  # offseason, nothing to poll
    internal_week = espn_to_internal(espn_week, espn_st)
    newly_completed = sync_scores(db, espn_season, internal_week)

    if newly_completed > 0:
        log.info("Poll: %d games completed in week %d", newly_completed, internal_week)
        _update_elo_for_week(db, espn_season, internal_week)

    # See the note in app.py::do_sync -- this must not write
    # current_season directly, or a season can roll over with no
    # between-season Elo reversion.
    # Keep the upcoming slates available without anyone clicking Fetch.
    try:
        from elogim.app import _sync_upcoming_weeks

        _sync_upcoming_weeks(db, espn_season, internal_week)
    except EspnUnavailable as e:
        log.warning("Could not sync the upcoming weeks -- ESPN unreachable: %s", e)
    except Exception:
        log.exception("Could not sync the upcoming weeks")

    set_current_season_week(db, espn_season, internal_week)
    return True


def _update_elo_for_week(db, season: int, week: int) -> None:
    """Update Elo ratings for completed games not yet applied to team ratings."""
    games = db.execute(
        """SELECT * FROM games
           WHERE season = ? AND week = ? AND completed = 1
           AND home_score IS NOT NULL AND elo_applied = 0
           AND season_type != 1""",
        (season, week),
    ).fetchall()

    for game in games:
        # Before the ratings move -- see snapshot_pregame_line.
        snapshot_pregame_line(db, game)

        home_elo = db.execute(
            "SELECT elo FROM teams WHERE abbr = ?", (game["home_team"],)
        ).fetchone()["elo"]
        away_elo = db.execute(
            "SELECT elo FROM teams WHERE abbr = ?", (game["away_team"],)
        ).fetchone()["elo"]

        is_neutral = bool(game["neutral"]) if "neutral" in game.keys() else False
        new_home, new_away = update_ratings(
            home_elo, away_elo, game["home_score"], game["away_score"], is_neutral
        )
        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_home, game["home_team"]))
        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_away, game["away_team"]))
        db.execute("UPDATE games SET elo_applied = 1 WHERE id = ?", (game["id"],))

    db.commit()


def start_scheduler() -> None:
    """Start the background score polling scheduler."""
    global _started
    if _started:
        return

    # Start on the slow cadence: the first poll retunes to a minute if a game
    # turns out to be in progress (see _retune). Starting slow rather than fast
    # is what stops a cold start during a slate from making its first act a
    # burst of requests before it knows anything about the slate.
    scheduler.add_job(
        poll_scores,
        "interval",
        seconds=IDLE_POLL_SECONDS,
        id=POLL_JOB_ID,
        replace_existing=True,
        max_instances=1,
    )

    scheduler.start()
    _started = True
    log.info("Background score poller started (every %d seconds)", IDLE_POLL_SECONDS)


def stop_scheduler() -> None:
    """Stop the background scheduler."""
    global _started
    if _started:
        scheduler.shutdown(wait=False)
        _started = False
