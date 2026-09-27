"""
Background task scheduler for auto-updating scores from ESPN.

Polls ESPN every 5 minutes on game days (Thursday, Sunday, Monday
during the NFL season). When a game completes, updates scores and
recalculates Elo ratings automatically.

The poll itself runs around the clock, but it only touches the database when
ESPN's scoreboard has moved. See _needs_db.
"""

import logging
import os
import threading
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from elogim.data import (
    get_db,
    init_db,
    set_current_season_week,
    set_setting,
    snapshot_pregame_line,
)
from elogim.elo import update_ratings

log = logging.getLogger(__name__)

scheduler = BackgroundScheduler(daemon=True)
_started = False

# The longest the poller goes without a database write while the scoreboard
# stands still. Upcoming schedules and score corrections outside the current
# week do not show up in the fingerprint, so something has to look now and
# then; three hours is eight looks a day instead of 288.
QUIET_RESYNC = timedelta(hours=3)

# How soon a poll whose upcoming-week pull failed tries again: the next poll,
# then doubling up to QUIET_RESYNC. A hiccup clears in five minutes; a pull
# that fails every time (a week ESPN refuses, a model that raises) costs a
# handful of wakes a day rather than every poll. The slack keeps a poll that
# fires a moment early from missing its turn.
UPCOMING_RETRY_FIRST = timedelta(minutes=5)
_POLL_SLACK = timedelta(seconds=30)

# In-process only, which is safe because the app runs one gunicorn worker
# (see DEPLOY.md > Important). A restart forgets them, and the first poll
# after it simply does the full sync.
_last_fingerprint = None
_last_db_sync: datetime | None = None
_confirmed_fresh_at: datetime | None = None
# Bumped by forget_last_write. A poll that sees it move while it runs does not
# record its fingerprint, since that fingerprint may describe rows another
# writer has since overwritten.
_write_generation = 0
_upcoming_failures = 0
_upcoming_retry_at: datetime | None = None
# The poller runs on the scheduler's thread and forget_last_write on request
# threads; every check-then-set of the state above happens under this.
_state_lock = threading.Lock()


def _upcoming_retry_delay(failures: int) -> timedelta:
    return min(UPCOMING_RETRY_FIRST * 2 ** (failures - 1), QUIET_RESYNC)


def _fingerprint(season: int, week: int, games: list[dict]) -> tuple:
    """Everything sync_scores could write, and nothing it could not.

    Clock and down-and-distance change every poll during a game but are never
    stored, so leaving them out is what lets a scoreless stretch stay quiet.
    """
    return (
        season,
        week,
        tuple(
            sorted(
                (g["espn_id"], g["status"], g["home_score"], g["away_score"])
                for g in games
            )
        ),
    )


def _needs_db(fingerprint: tuple, now: datetime) -> bool:
    """Whether this poll has anything to write.

    The database is Neon, which suspends after five idle minutes and bills by
    the hour it is awake. A write every five minutes means it never
    suspends while the app is up: ~570 hours a month across the Render
    windows in DEPLOY.md, ~730 on an always-on host, against a free
    allowance of ~400 at the smallest size (100 CU-hours at 0.25 CU). So a
    poll that finds the scoreboard exactly as it last wrote it goes back to
    sleep without opening a connection. Live scores still land within five
    minutes, because a live score is a changed fingerprint.
    """
    if fingerprint != _last_fingerprint or _last_db_sync is None:
        return True
    if _upcoming_retry_at is not None and now >= _upcoming_retry_at:
        return True
    return now - _last_db_sync >= QUIET_RESYNC


def confirmed_fresh_within(max_age: timedelta) -> bool:
    """True if a poll has checked ESPN against the database recently.

    Lets a page load skip its own catch-up sync: when the poller skips the
    database it also skips writing last_score_sync, so that timestamp alone
    would make every page load in a quiet stretch sync inline.
    """
    if _confirmed_fresh_at is None:
        return False
    return datetime.now(timezone.utc) - _confirmed_fresh_at < max_age


def forget_last_write() -> None:
    """Make the next poll write, whatever the scoreboard says.

    For anything else that writes the games table. /sync's sync_week
    overwrites every game it pulls, finished ones included, so a lagging
    ESPN answer there can mark a final game unfinished again. The scoreboard
    the poller fingerprinted has not moved, so without this the poller would
    skip the database -- and keep vouching for the board -- until QUIET_RESYNC.
    """
    global _last_fingerprint, _confirmed_fresh_at, _write_generation
    with _state_lock:
        _write_generation += 1
        _last_fingerprint = None
        _confirmed_fresh_at = None


def _reset_poll_state() -> None:
    """Forget the last poll. For tests."""
    global _last_fingerprint, _last_db_sync, _confirmed_fresh_at, _write_generation
    global _upcoming_failures, _upcoming_retry_at
    with _state_lock:
        _last_fingerprint = None
        _last_db_sync = None
        _confirmed_fresh_at = None
        _write_generation = 0
        _upcoming_failures = 0
        _upcoming_retry_at = None


def poll_scores() -> None:
    """Fetch current scores from ESPN and update completed games."""
    global _last_fingerprint, _last_db_sync, _confirmed_fresh_at
    global _upcoming_failures, _upcoming_retry_at
    from elogim.espn import EspnUnavailable, fetch_week, sync_scores, get_current_nfl_week
    from elogim.weeks import espn_to_internal, internal_to_espn

    try:
        espn_season, espn_week, espn_st = get_current_nfl_week()
    except EspnUnavailable as e:
        # An ESPN outage is weather, not a bug in here. A traceback every
        # poll for hours buries the lines that do mean something.
        log.warning("Poll skipped -- ESPN unreachable: %s", e)
        return
    except Exception:
        log.exception("Failed to get current NFL week from ESPN")
        return

    if espn_st not in (1, 2, 3):
        return  # offseason, nothing to poll
    internal_week = espn_to_internal(espn_week, espn_st)

    try:
        # Fetched once and handed to sync_scores below. Two requests could
        # get two answers -- ESPN is behind a CDN -- and recording the newer
        # one's fingerprint after writing the older one's scores would leave
        # the board wrong until QUIET_RESYNC.
        games = fetch_week(espn_season, *internal_to_espn(internal_week))
    except EspnUnavailable as e:
        log.warning("Poll skipped -- ESPN unreachable: %s", e)
        return
    except Exception:
        log.exception("Failed to fetch the current week from ESPN")
        return

    now = datetime.now(timezone.utc)
    fingerprint = _fingerprint(espn_season, internal_week, games)
    with _state_lock:
        if not _needs_db(fingerprint, now):
            _confirmed_fresh_at = now
            return
        generation = _write_generation

    upcoming_ok = True
    db = get_db()
    try:
        newly_completed = sync_scores(db, espn_season, internal_week, games)

        if newly_completed > 0:
            log.info("Poll: %d games completed in week %d", newly_completed, internal_week)
            _update_elo_for_week(db, espn_season, internal_week)

        # See the note in app.py::do_sync -- this must not write
        # current_season directly, or a season can roll over with no
        # between-season Elo reversion.
        # Keep the upcoming slates available without anyone clicking Fetch.
        try:
            from elogim.app import _sync_upcoming_weeks

            upcoming_ok = _sync_upcoming_weeks(db, espn_season, internal_week)
        except EspnUnavailable as e:
            upcoming_ok = False
            log.warning("Could not sync the upcoming weeks -- ESPN unreachable: %s", e)
        except Exception:
            upcoming_ok = False
            log.exception("Could not sync the upcoming weeks")

        set_current_season_week(db, espn_season, internal_week)
        set_setting(db, "last_score_sync", now.isoformat())
        db.commit()
    except Exception:
        # Leave the fingerprint alone so the next poll tries again.
        log.exception("Error during score poll")
        return
    finally:
        db.close()

    with _state_lock:
        if generation != _write_generation:
            # /sync overwrote the week while this poll ran, so the fingerprint
            # may not describe what is stored: leave it unrecorded and let the
            # next poll write again rather than wait on QUIET_RESYNC.
            return
        _last_fingerprint = fingerprint
        _last_db_sync = now
        _confirmed_fresh_at = now
        if upcoming_ok:
            _upcoming_failures = 0
            _upcoming_retry_at = None
        else:
            # The current week is written and can be vouched for; the missing
            # schedule is not in the fingerprint, so book its retry here.
            _upcoming_failures += 1
            _upcoming_retry_at = now + _upcoming_retry_delay(_upcoming_failures) - _POLL_SLACK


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
    global _started, _wanted
    if _started:
        return
    _wanted = True
    if not _fork_hooks_registered:
        _register_fork_hooks()

    # Poll every 5 minutes on game days
    # During the NFL season (Sep-Feb), games happen on Thu/Sun/Mon
    # We poll on all days to catch schedule changes and score corrections
    scheduler.add_job(
        poll_scores,
        "interval",
        minutes=5,
        id="poll_scores",
        replace_existing=True,
        max_instances=1,
    )

    scheduler.start()
    _started = True
    log.info("Background score poller started (every 5 minutes) in pid %d", os.getpid())


def stop_scheduler() -> None:
    """Stop the background scheduler."""
    global _started, _wanted
    _wanted = False
    if _started:
        scheduler.shutdown(wait=False)
        _started = False


# Render's default GUNICORN_CMD_ARGS carries --preload, so wsgi.py -- and
# start_scheduler with it -- runs in the gunicorn master, and the worker that
# serves every request is forked from it afterwards. A fork keeps only the
# thread that called it: the poller went on running in the master, where
# nothing it recorded reached the worker. The worker never saw a confirmed
# scoreboard, so no cron ping ever rested and Neon never slept, and the
# master never saw /sync's forget_last_write. So the poller moves across the
# fork: stopped in the parent before it, started afresh in the child.
#
# Once only, master to worker. The master keeps handing it to each worker it
# forks (a respawn after a crash or --max-requests), but a worker that took it
# over keeps it: the requests it shares state with are served there, so a
# fork of the worker's own must not carry it off to a short-lived child.
_wanted = False
_fork_hooks_registered = False
_took_over = False


def _register_fork_hooks() -> None:
    global _fork_hooks_registered
    # Unix only, and so is gunicorn; elsewhere there is no fork to follow.
    if hasattr(os, "register_at_fork"):
        os.register_at_fork(before=_stop_before_fork, after_in_child=_start_after_fork)
    _fork_hooks_registered = True


def _stop_before_fork() -> None:
    global _started
    if _started and not _took_over:
        log.info("Handing the poller from pid %d to the process it forks", os.getpid())
        # wait=True: a poll caught mid-run would fork with _state_lock held.
        scheduler.shutdown(wait=True)
        _started = False


def _start_after_fork() -> None:
    global scheduler, _took_over
    if _wanted and not _took_over:
        _took_over = True
        # The inherited scheduler thinks it is running; its thread is gone.
        scheduler = BackgroundScheduler(daemon=True)
        try:
            start_scheduler()
        except Exception:
            # Raised from inside os.fork() this would print as "Exception
            # ignored" and leave the worker without a poller, unlogged.
            log.exception("Could not start the poller in the forked worker")
