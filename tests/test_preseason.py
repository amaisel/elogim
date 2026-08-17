"""Preseason must be pickable but must not affect Elo or season scoring."""

import os

import pytest

import elogim.data as data
from elogim.data import enter_score, get_db, init_db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]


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


def _add_game(db, season=2026, week=1, home="KC", away="BAL", season_type=2):
    row = db.execute(
        """INSERT INTO games (season, week, home_team, away_team, season_type)
           VALUES (?, ?, ?, ?, ?) RETURNING id""",
        (season, week, home, away, season_type),
    ).fetchone()
    db.commit()
    return row["id"]


def _elo(db, abbr):
    return db.execute("SELECT elo FROM teams WHERE abbr = ?", (abbr,)).fetchone()["elo"]


def test_enter_score_ignores_elo_for_preseason(db):
    before_kc, before_bal = _elo(db, "KC"), _elo(db, "BAL")
    gid = _add_game(db, week=-2, season_type=1)
    enter_score(db, gid, 31, 3)
    assert _elo(db, "KC") == before_kc
    assert _elo(db, "BAL") == before_bal


def test_enter_score_still_updates_elo_for_regular_season(db):
    before_kc = _elo(db, "KC")
    gid = _add_game(db, week=1, season_type=2)
    enter_score(db, gid, 31, 3)
    assert _elo(db, "KC") > before_kc


def test_preseason_game_is_marked_completed(db):
    gid = _add_game(db, week=-2, season_type=1)
    enter_score(db, gid, 31, 3)
    row = db.execute("SELECT completed, home_score FROM games WHERE id = ?", (gid,)).fetchone()
    assert row["completed"] == 1
    assert row["home_score"] == 31


from elogim.data import get_leaderboard, get_or_create_user, get_scoreboard, make_pick
from elogim.models import get_model_accuracy
from elogim.weeks import PHASE_PRESEASON, PHASE_REGULAR


def _completed_game(db, week, season_type, home_score, away_score, season=2026):
    gid = _add_game(db, season=season, week=week, season_type=season_type)
    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1 WHERE id = ?",
        (home_score, away_score, gid),
    )
    db.commit()
    return gid


def test_scoreboard_and_leaderboard_ignore_preseason(db):
    alice = get_or_create_user(db, "alice")

    # One preseason game and one regular game, both picked confidently and
    # both won by the home team.
    pre = _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
    reg = _completed_game(db, week=1, season_type=2, home_score=24, away_score=17)
    for gid in (pre, reg):
        db.execute(
            "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
            (alice["id"], gid, "KC", 0.9),
        )
    db.commit()

    regular = get_scoreboard(db, 2026, alice["id"], phase=PHASE_REGULAR)
    preseason = get_scoreboard(db, 2026, alice["id"], phase=PHASE_PRESEASON)

    assert regular["total_games"] == 1
    assert preseason["total_games"] == 1

    reg_board = get_leaderboard(db, 2026, phase=PHASE_REGULAR)
    pre_board = get_leaderboard(db, 2026, phase=PHASE_PRESEASON)
    assert reg_board[0]["picks"] == 1
    assert pre_board[0]["picks"] == 1
    # Same pick on both, so identical points — but counted separately, not summed.
    assert reg_board[0]["points"] == pre_board[0]["points"]


def test_scoreboard_defaults_to_regular_season(db):
    alice = get_or_create_user(db, "alice")
    _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
    board = get_scoreboard(db, 2026, alice["id"])
    assert board["total_games"] == 0


def test_model_accuracy_ignores_preseason(db):
    from elogim.models import init_models

    init_models(db)
    pre = _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
    reg = _completed_game(db, week=1, season_type=2, home_score=24, away_score=17)
    for gid in (pre, reg):
        db.execute(
            """INSERT INTO model_predictions (model_name, game_id, home_prob, spread)
               VALUES (?, ?, ?, ?)""",
            ("538 Elo", gid, 0.6, -3.0),
        )
    db.commit()

    regular = get_model_accuracy(db, 2026, phase=PHASE_REGULAR)
    preseason = get_model_accuracy(db, 2026, phase=PHASE_PRESEASON)
    # The registered model's display name is "538 Elo" (models.py:71).
    assert regular["538 Elo"]["total"] == 1
    assert preseason["538 Elo"]["total"] == 1


def test_sync_week_stores_preseason_games(db, monkeypatch):
    """A preseason internal week must fetch ESPN seasontype=1 and store the
    games with season_type = 1."""
    import elogim.espn as espn

    captured = {}

    def fake_fetch(season, week, season_type=2, timeout=15):
        captured["season"] = season
        captured["week"] = week
        captured["season_type"] = season_type
        return [
            {
                "espn_id": "401700001",
                "home_team": "KC",
                "away_team": "BAL",
                "home_score": None,
                "away_score": None,
                "kickoff": "2026-08-21T00:00Z",
                "status": "STATUS_SCHEDULED",
                "neutral": False,
                "season_type": season_type,
            }
        ]

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    result = espn.sync_week(db, 2026, -2, season_type=1)

    assert captured["week"] == 3       # internal -2 -> ESPN preseason week 3
    assert captured["season_type"] == 1
    assert result["inserted"] == 1

    row = db.execute("SELECT week, season_type FROM games WHERE espn_id = ?", ("401700001",)).fetchone()
    assert row["week"] == -2
    assert row["season_type"] == 1


def test_sync_week_route_stores_preseason_at_negative_week(db, monkeypatch):
    """Regression test: POST /sync-week/<week> must store the game at the
    NEGATIVE internal week, not the positive ESPN week it converts to.

    do_sync_week previously converted the internal week to an ESPN week
    (internal_to_espn) and then passed that already-converted value to
    espn.sync_week as its "week" argument. sync_week takes an INTERNAL week
    and inserts it verbatim into games.week, so the route was storing
    preseason (and postseason) games under the wrong week number.
    """
    import elogim.espn as espn
    from elogim.app import app
    from elogim.data import get_or_create_user

    def fake_fetch(season, week, season_type=2, timeout=15):
        assert week == 3          # internal -2 -> ESPN preseason week 3
        assert season_type == 1
        return [
            {
                "espn_id": "401700002",
                "home_team": "KC",
                "away_team": "BAL",
                "home_score": None,
                "away_score": None,
                "kickoff": "2026-08-21T00:00Z",
                "status": "STATUS_SCHEDULED",
                "neutral": False,
                "season_type": season_type,
            }
        ]

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)

    alice = get_or_create_user(db, "alice")

    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        resp = client.post("/sync-week/-2")

    assert resp.status_code == 200
    assert resp.get_json()["inserted"] == 1

    row = db.execute(
        "SELECT week, season_type FROM games WHERE espn_id = ?", ("401700002",)
    ).fetchone()
    assert row["week"] == -2
    assert row["season_type"] == 1
