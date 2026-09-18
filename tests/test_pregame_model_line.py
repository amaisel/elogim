"""A finished game must show the forecast the model actually made.

The model line on each card was computed from current team ratings. That is
right for a game not yet played and wrong the moment one is graded: applying
the result moves both teams, so a completed card showed a number that had
already absorbed the outcome it was supposedly predicting -- and kept drifting
for the rest of the season as those teams played on.

Three separate paths apply a result (the admin/manual entry in enter_score,
the sync in app, the background poller in tasks). Each has to freeze the line
before it moves the ratings, so each is covered here.
"""

import os

import pytest

import elogim.data as data
from elogim.data import add_game, enter_score, get_db, get_week_games, init_db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["game_live", "picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]


@pytest.fixture
def db(tmp_path, monkeypatch):
    if TEST_DATABASE_URL:
        monkeypatch.setattr(data, "DATABASE_URL", TEST_DATABASE_URL)
        conn = get_db()
        for table in ALL_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
        conn.commit()
        conn.close()
    else:
        monkeypatch.setattr(data, "DATABASE_URL", "")
        monkeypatch.setattr(data, "DB_PATH", tmp_path / "test.db")
    init_db()
    conn = get_db()
    yield conn
    conn.close()


def _line(db, week=1):
    game = get_week_games(db, 2026, week)[0]
    return game["home_prob"], game["spread"]


def _blowout(db, game_id):
    """A 42-0 home win: big enough that the ratings move unmistakably."""
    enter_score(db, game_id, 42, 0)


def test_a_completed_game_keeps_the_line_it_had_before_kickoff(db):
    db.execute("UPDATE teams SET elo = 1600 WHERE abbr = 'KC'")
    db.execute("UPDATE teams SET elo = 1400 WHERE abbr = 'LV'")
    game_id = add_game(db, 2026, 1, "KC", "LV")
    db.commit()

    before_prob, before_spread = _line(db)
    _blowout(db, game_id)
    after_prob, after_spread = _line(db)

    assert after_prob == before_prob
    assert after_spread == before_spread

    # And the ratings really did move, so this is not a no-op test.
    assert db.execute(
        "SELECT elo FROM teams WHERE abbr = 'KC'"
    ).fetchone()["elo"] > 1600


def test_an_unplayed_game_still_tracks_live_ratings(db):
    """Freezing must apply to results only; an upcoming game should follow
    its teams as they win and lose in the weeks before it."""
    db.execute("UPDATE teams SET elo = 1500 WHERE abbr = 'KC'")
    db.execute("UPDATE teams SET elo = 1500 WHERE abbr = 'LV'")
    add_game(db, 2026, 2, "KC", "LV")
    db.commit()
    before, _ = _line(db, week=2)

    earlier = add_game(db, 2026, 1, "KC", "DEN")
    db.commit()
    _blowout(db, earlier)

    assert _line(db, week=2)[0] > before


def test_re_grading_does_not_overwrite_the_original_forecast(db):
    """A corrected score re-applies ratings; the stored line is what the
    model thought before the game, and a second write would compute it from
    ratings that already contain the result."""
    db.execute("UPDATE teams SET elo = 1600 WHERE abbr = 'KC'")
    db.execute("UPDATE teams SET elo = 1400 WHERE abbr = 'LV'")
    game_id = add_game(db, 2026, 1, "KC", "LV")
    db.commit()

    original, _ = _line(db)
    _blowout(db, game_id)
    enter_score(db, game_id, 17, 14)

    assert _line(db)[0] == original


@pytest.mark.parametrize("path", ["sync", "poller"])
def test_the_background_paths_freeze_the_line_too(db, path):
    """enter_score is the manual route. Sync and the poller apply results
    with their own loops, and a fix in one is not a fix in the others."""
    db.execute("UPDATE teams SET elo = 1600 WHERE abbr = 'KC'")
    db.execute("UPDATE teams SET elo = 1400 WHERE abbr = 'LV'")
    game_id = add_game(db, 2026, 1, "KC", "LV")
    db.commit()
    before, _ = _line(db)

    # Mark it final WITHOUT going through enter_score, the way ESPN sync does.
    db.execute(
        "UPDATE games SET home_score = 42, away_score = 0, completed = 1, "
        "elo_applied = 0 WHERE id = ?",
        (game_id,),
    )
    db.commit()

    if path == "sync":
        from elogim.app import _update_elo_for_completed as apply_results
    else:
        from elogim.tasks import _update_elo_for_week as apply_results
    apply_results(db, 2026, 1)

    assert db.execute(
        "SELECT elo FROM teams WHERE abbr = 'KC'"
    ).fetchone()["elo"] > 1600, "the path under test did not apply ratings"
    assert _line(db)[0] == before


def test_a_preseason_game_freezes_its_line_too(db):
    """A preseason result never moves ratings, so no rating path would ever
    reach it -- but the regular season moves the same teams for months
    afterwards, and an unfrozen preseason card drifts with them."""
    db.execute("UPDATE teams SET elo = 1600 WHERE abbr = 'KC'")
    db.execute("UPDATE teams SET elo = 1400 WHERE abbr = 'LV'")
    pre_id = add_game(db, 2026, -1, "KC", "LV")
    db.commit()
    assert db.execute(
        "SELECT season_type FROM games WHERE id = ?", (pre_id,)
    ).fetchone()["season_type"] == 1, "fixture must be a preseason game"

    before = get_week_games(db, 2026, -1)[0]["home_prob"]
    enter_score(db, pre_id, 20, 17)

    # Move the same teams with a regular-season blowout.
    _blowout(db, add_game(db, 2026, 1, "KC", "LV"))

    assert get_week_games(db, 2026, -1)[0]["home_prob"] == before


def test_sync_freezes_the_line_when_it_marks_a_game_final(db, monkeypatch):
    """ESPN sync writes completed=1 directly, without going through
    enter_score, and it is the only path that ever finalises a preseason
    game."""
    import elogim.espn as espn

    db.execute("UPDATE teams SET elo = 1600 WHERE abbr = 'KC'")
    db.execute("UPDATE teams SET elo = 1400 WHERE abbr = 'LV'")
    game_id = add_game(db, 2026, 1, "KC", "LV")
    db.execute("UPDATE games SET espn_id = 'e1' WHERE id = ?", (game_id,))
    db.commit()
    before = get_week_games(db, 2026, 1)[0]["home_prob"]

    monkeypatch.setattr(espn, "fetch_week", lambda *a, **k: [{
        "espn_id": "e1", "home_score": 42, "away_score": 0,
        "status": "STATUS_FINAL",
    }])
    assert espn.sync_scores(db, 2026, 1) == 1

    from elogim.app import _update_elo_for_completed
    _update_elo_for_completed(db, 2026, 1)

    assert db.execute(
        "SELECT elo FROM teams WHERE abbr = 'KC'"
    ).fetchone()["elo"] > 1600
    assert get_week_games(db, 2026, 1)[0]["home_prob"] == before
