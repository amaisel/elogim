"""Catching a live database up with the code deployed against it.

The frozen model line shipped without a PostgreSQL migration, so the deployed
Neon database went on marking games final with nowhere to store the line.
Those games are already over: the only honest line left to freeze is the one
the ratings still show, and that is only honest while nothing has moved them
since -- preseason results never do, a regular-season result always does.
"""

import os

import pytest

import elogim.data as data
import elogim.models as models
from elogim.data import (
    add_game,
    backfill_pregame_lines,
    enter_score,
    get_db,
    get_week_games,
    init_db,
)
from elogim.elo import win_probability
from elogim.reconcile import main as reconcile_main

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


def _finish_without_a_line(db, game_id, home=24, away=17):
    """Mark a game final the way a database with no line column did: score
    and completed set, nothing frozen, no ratings moved."""
    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1 WHERE id = ?",
        (home, away, game_id),
    )
    db.commit()


def test_backfill_freezes_the_line_the_card_shows_today(db):
    db.execute("UPDATE teams SET elo = 1600 WHERE abbr = 'KC'")
    db.execute("UPDATE teams SET elo = 1400 WHERE abbr = 'LV'")
    game_id = add_game(db, 2026, -1, "KC", "LV")
    db.commit()
    shown = get_week_games(db, 2026, -1)[0]["home_prob"]

    _finish_without_a_line(db, game_id)
    assert backfill_pregame_lines(db) == 1

    row = db.execute(
        "SELECT pregame_home_prob FROM games WHERE id = ?", (game_id,)
    ).fetchone()
    assert row["pregame_home_prob"] == pytest.approx(win_probability(1600, 1400))
    # And the card goes on showing what it showed before the backfill.
    assert get_week_games(db, 2026, -1)[0]["home_prob"] == shown


def test_a_backfilled_line_no_longer_drifts(db):
    """The point of the exercise: once frozen, other teams' results stop
    moving a finished game's card."""
    preseason = add_game(db, 2026, -1, "KC", "LV")
    db.commit()
    _finish_without_a_line(db, preseason)
    backfill_pregame_lines(db)
    frozen = get_week_games(db, 2026, -1)[0]["home_prob"]

    enter_score(db, add_game(db, 2026, 1, "KC", "DEN"), 42, 0)
    assert db.execute("SELECT elo FROM teams WHERE abbr = 'KC'").fetchone()["elo"] > 1500
    assert get_week_games(db, 2026, -1)[0]["home_prob"] == frozen


def test_backfill_is_idempotent(db):
    _finish_without_a_line(db, add_game(db, 2026, -1, "KC", "LV"))
    assert backfill_pregame_lines(db) == 1
    assert backfill_pregame_lines(db) == 0


def test_backfill_leaves_an_existing_line_alone(db):
    """A line frozen at kickoff is the real forecast; today's ratings are not
    allowed to overwrite it."""
    game_id = add_game(db, 2026, 1, "KC", "LV")
    db.commit()
    enter_score(db, game_id, 24, 17)
    original = db.execute(
        "SELECT pregame_home_prob FROM games WHERE id = ?", (game_id,)
    ).fetchone()["pregame_home_prob"]

    backfill_pregame_lines(db)
    assert db.execute(
        "SELECT pregame_home_prob FROM games WHERE id = ?", (game_id,)
    ).fetchone()["pregame_home_prob"] == original


def test_backfill_refuses_once_a_result_has_moved_the_ratings(db):
    """Today's ratings are only the pre-kickoff ratings while nothing has
    been applied. After that, refuse rather than invent a forecast."""
    _finish_without_a_line(db, add_game(db, 2026, -1, "KC", "LV"))
    enter_score(db, add_game(db, 2026, 1, "SEA", "NE"), 42, 0)

    with pytest.raises(ValueError, match="already moved the ratings"):
        backfill_pregame_lines(db)


def test_backfill_refuses_for_a_season_that_is_already_history(db):
    _finish_without_a_line(db, add_game(db, 2025, -1, "KC", "LV"))
    add_game(db, 2026, 1, "SEA", "NE")
    db.commit()

    with pytest.raises(ValueError, match="pre-kickoff ratings are gone"):
        backfill_pregame_lines(db)


# --- the CLI ---

def test_report_names_the_drift_without_changing_anything(db, monkeypatch, capsys):
    _finish_without_a_line(db, add_game(db, 2026, -1, "KC", "LV"))
    db.execute(
        "INSERT INTO model_predictions (model_name, game_id, home_prob, spread) "
        "VALUES ('538 Elo', ?, 0.569, -1.5)",
        (db.execute("SELECT id FROM games").fetchone()["id"],),
    )
    db.commit()

    assert reconcile_main([]) == 0
    out = capsys.readouterr().out
    assert "1 finished game(s) have no frozen model line" in out
    assert "'538 Elo'" in out
    assert db.execute(
        "SELECT pregame_home_prob FROM games"
    ).fetchone()["pregame_home_prob"] is None


def test_apply_freezes_lines_and_leaves_retired_rows_by_default(db, capsys):
    game_id = add_game(db, 2026, -1, "KC", "LV")
    db.commit()
    _finish_without_a_line(db, game_id)
    db.execute(
        "INSERT INTO model_predictions (model_name, game_id, home_prob, spread) "
        "VALUES ('538 Elo', ?, 0.569, -1.5)",
        (game_id,),
    )
    db.commit()

    assert reconcile_main(["--apply"]) == 0
    assert db.execute(
        "SELECT pregame_home_prob FROM games WHERE id = ?", (game_id,)
    ).fetchone()["pregame_home_prob"] is not None
    assert db.execute("SELECT COUNT(*) AS c FROM model_predictions").fetchone()["c"] == 1


def test_dropping_retired_models_spares_a_registered_one(db, capsys):
    """Only models this code no longer knows about are deleted."""

    class Stub(models.BaseModel):
        name = "Live Model"

        def predict(self, game):
            return 0.5

        def update(self, game, home_score, away_score):
            pass

        def season_reset(self):
            pass

    game_id = add_game(db, 2026, -1, "KC", "LV")
    db.commit()
    for name in ("538 Elo", "Live Model"):
        db.execute(
            "INSERT INTO model_predictions (model_name, game_id, home_prob, spread) "
            "VALUES (?, ?, 0.5, 0)",
            (name, game_id),
        )
    db.commit()

    models.clear_models()
    models.register_model(Stub())
    try:
        assert reconcile_main(["--apply", "--drop-retired-models"]) == 0
    finally:
        models.clear_models()

    remaining = [
        r["model_name"]
        for r in db.execute("SELECT model_name FROM model_predictions").fetchall()
    ]
    assert remaining == ["Live Model"]


def test_report_survives_a_database_that_is_a_schema_behind(tmp_path, monkeypatch, capsys):
    """The live Neon database had no pregame_home_prob at all, so a report
    that asks about frozen lines first would die on the column it came to
    look for."""
    import sqlite3

    from elogim.reconcile import _report

    path = tmp_path / "behind.db"
    legacy = sqlite3.connect(str(path))
    legacy.execute(
        """CREATE TABLE games (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            season INTEGER NOT NULL,
            week INTEGER NOT NULL,
            home_team TEXT NOT NULL,
            away_team TEXT NOT NULL,
            home_score INTEGER,
            away_score INTEGER,
            completed INTEGER NOT NULL DEFAULT 0
        )"""
    )
    legacy.execute(
        """CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            created_at TEXT
        )"""
    )
    legacy.execute(
        """CREATE TABLE model_predictions (
            model_name TEXT NOT NULL,
            game_id INTEGER NOT NULL,
            home_prob REAL NOT NULL,
            spread REAL
        )"""
    )
    legacy.commit()
    legacy.close()

    monkeypatch.setattr(data, "DATABASE_URL", "")
    monkeypatch.setattr(data, "DB_PATH", path)
    conn = get_db()
    try:
        lines = _report(conn)
    finally:
        conn.close()

    assert any("pregame_home_prob" in line for line in lines)
    assert any("pin_hash" in line for line in lines)
