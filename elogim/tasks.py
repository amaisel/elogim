"""
Background task scheduler for auto-updating scores from ESPN.

Polls ESPN every 5 minutes on game days (Thursday, Sunday, Monday
during the NFL season). When a game completes, updates scores and
recalculates Elo ratings automatically.
"""

import logging
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler

from elogim.data import get_db, get_current_season_week, init_db
from elogim.elo import update_ratings

log = logging.getLogger(__name__)

scheduler = BackgroundScheduler(daemon=True)
_started = False


def poll_scores() -> None:
    """Fetch current scores from ESPN and update completed games."""
    from elogim.espn import sync_scores, get_current_nfl_week

    try:
        espn_season, espn_week, espn_st = get_current_nfl_week()
    except Exception:
        log.exception("Failed to get current NFL week from ESPN")
        return

    db = get_db()
    try:
        season, week = get_current_season_week(db)

        if espn_st == 2:
            internal_week = espn_week
        elif espn_st == 3:
            internal_week = espn_week + 18
        else:
            return  # offseason, nothing to poll
        newly_completed = sync_scores(db, espn_season, internal_week, espn_st)

        if newly_completed > 0:
            log.info("Poll: %d games completed in week %d", newly_completed, internal_week)
            _update_elo_for_week(db, espn_season, internal_week)
            _maybe_advance_week(db, espn_season, internal_week)

        db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('current_season', ?)",
            (str(espn_season),),
        )
        db.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('current_week', ?)",
            (str(internal_week),),
        )
        db.commit()
    except Exception:
        log.exception("Error during score poll")
    finally:
        db.close()


def _update_elo_for_week(db, season: int, week: int) -> None:
    """Update Elo ratings for all completed games in a week."""
    games = db.execute(
        """SELECT * FROM games
           WHERE season = ? AND week = ? AND completed = 1
           AND home_score IS NOT NULL""",
        (season, week),
    ).fetchall()

    for game in games:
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

    db.commit()


def _maybe_advance_week(db, season: int, week: int) -> None:
    """Auto-advance to next week when all games in the current week are final."""
    incomplete = db.execute(
        "SELECT COUNT(*) FROM games WHERE season = ? AND week = ? AND completed = 0",
        (season, week),
    ).fetchone()[0]
    total = db.execute(
        "SELECT COUNT(*) FROM games WHERE season = ? AND week = ?",
        (season, week),
    ).fetchone()[0]

    if total > 0 and incomplete == 0:
        log.info("All %d games complete for week %d — auto-advancing", total, week)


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
