"""
Background task scheduler for auto-updating scores from ESPN.

Polls ESPN every 5 minutes on game days (Thursday, Sunday, Monday
during the NFL season). When a game completes, updates scores and
recalculates Elo ratings automatically.
"""

import logging
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from elogim.data import (
    get_db,
    get_current_season_week,
    init_db,
    set_current_season_week,
    set_setting,
    snapshot_pregame_line,
)
from elogim.elo import update_ratings

log = logging.getLogger(__name__)

scheduler = BackgroundScheduler(daemon=True)
_started = False


def poll_scores() -> None:
    """Fetch current scores from ESPN and update completed games."""
    from elogim.espn import EspnUnavailable, sync_scores, get_current_nfl_week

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

    db = get_db()
    try:
        season, week = get_current_season_week(db)

        from elogim.weeks import espn_to_internal

        if espn_st not in (1, 2, 3):
            return  # offseason, nothing to poll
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
        set_setting(db, "last_score_sync", datetime.now(timezone.utc).isoformat())
        db.commit()
    except Exception:
        log.exception("Error during score poll")
    finally:
        db.close()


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
    log.info("Background score poller started (every 5 minutes)")


def stop_scheduler() -> None:
    """Stop the background scheduler."""
    global _started
    if _started:
        scheduler.shutdown(wait=False)
        _started = False
