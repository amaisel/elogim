"""A game's result moves team ratings exactly once.

The score poller (a background thread) and page-load syncs (request
threads) both apply finished games. Each used to read "elo_applied = 0",
compute, and write: when the two interleaved, the result was applied
twice (KC 1518 -> 1534 in the reviewer's repro). apply_result claims the
game with a conditional UPDATE in the same transaction as the rating
change, so a second applier -- on any connection -- finds nothing to do.
"""

import os

import pytest

import elogim.data as data
from elogim.data import apply_result, enter_score, get_db, init_db
from elogim.elo import update_ratings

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


def _add_game(db, season=2026, week=1, home="KC", away="BAL"):
    row = db.execute(
        "INSERT INTO games (season, week, home_team, away_team) VALUES (?, ?, ?, ?) RETURNING id",
        (season, week, home, away),
    ).fetchone()
    db.commit()
    return row["id"]


def _finish(db, gid, home_score, away_score):
    # What an ESPN sync stores: a final score, not yet applied to ratings.
    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1, elo_applied = 0 WHERE id = ?",
        (home_score, away_score, gid),
    )
    db.commit()


def _elo(db, abbr):
    return db.execute("SELECT elo FROM teams WHERE abbr = ?", (abbr,)).fetchone()["elo"]


def test_second_applier_on_another_connection_does_nothing(db):
    gid = _add_game(db, home="KC", away="BAL")
    _finish(db, gid, 31, 10)
    expected_kc, expected_bal = update_ratings(_elo(db, "KC"), _elo(db, "BAL"), 31, 10)

    other = get_db()
    try:
        assert apply_result(db, gid) is True
        assert apply_result(other, gid) is False
    finally:
        other.close()

    assert _elo(db, "KC") == pytest.approx(expected_kc)
    assert _elo(db, "BAL") == pytest.approx(expected_bal)


def test_unfinished_game_is_not_applied(db):
    gid = _add_game(db)
    assert apply_result(db, gid) is False
    assert db.execute("SELECT elo_applied FROM games WHERE id = ?", (gid,)).fetchone()["elo_applied"] == 0


def test_re_entering_a_score_does_not_apply_the_result_again(db):
    gid = _add_game(db, home="KC", away="BAL")
    enter_score(db, gid, 31, 10)
    after_first = _elo(db, "KC")
    enter_score(db, gid, 31, 10)
    assert _elo(db, "KC") == pytest.approx(after_first)
