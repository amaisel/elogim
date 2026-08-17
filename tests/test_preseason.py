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
