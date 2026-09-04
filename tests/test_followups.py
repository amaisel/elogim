"""Coverage for the smaller follow-ups filed after the preseason branch."""

import os

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, get_or_create_user, get_week_games, init_db
from elogim.weeks import week_name, week_title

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


@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


# --- the login page does not list the roster ---

def test_login_does_not_list_other_players(client, db):
    create_player(db, "alice", "alice@example.test")
    body = client.get("/login").data.decode()
    assert "alice@example.test" not in body
    assert "Who's picking?" not in body


# --- prose reads correctly for every week ---

@pytest.mark.parametrize(
    "week,expected",
    [(-3, "Preseason Week 1"), (-1, "Preseason Week 3"), (5, "Week 5"),
     (19, "Wild Card Round"), (23, "Super Bowl")],
)
def test_week_name_is_prose_not_a_heading(week, expected):
    assert week_name(week) == expected


def test_week_title_still_reads_as_a_heading():
    assert week_title(5) == "Week 5 Matchups"
    assert week_name(5) == "Week 5"


# --- kickoff ordering must not depend on the database engine ---

def test_games_without_a_kickoff_sort_last(db):
    """Bare `ORDER BY kickoff` puts NULLs first on SQLite and last on
    PostgreSQL, so a manually added game jumped to the top locally and sat at
    the bottom in production."""
    db.execute(
        """INSERT INTO games (season, week, home_team, away_team, kickoff, season_type)
           VALUES (?, ?, 'KC', 'BAL', NULL, 2)""", (2026, 5))
    db.execute(
        """INSERT INTO games (season, week, home_team, away_team, kickoff, season_type)
           VALUES (?, ?, 'SF', 'SEA', '2026-10-04T17:00Z', 2)""", (2026, 5))
    db.commit()

    order = [(g["home_team"], g["kickoff"]) for g in get_week_games(db, 2026, 5)]
    assert order[0][0] == "SF", "scheduled games come first"
    assert order[-1][1] is None, "kickoff-less games come last on both engines"
