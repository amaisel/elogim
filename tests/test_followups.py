"""Coverage for the smaller follow-ups filed after the preseason branch."""

import os

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, get_or_create_user, get_week_games, init_db, list_players
from elogim.weeks import week_name, week_title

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


@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


# --- a code-less roster row must not appear on the sign-in picker ---

def test_list_players_reports_whether_a_player_has_a_code(db):
    create_player(db, "alice", "1234")
    get_or_create_user(db, "player1")  # legacy row, no code

    by_name = {p["username"]: p for p in list_players(db)}
    assert by_name["alice"]["has_code"] is True
    assert by_name["player1"]["has_code"] is False


def test_signin_picker_hides_players_who_cannot_sign_in(client, db):
    create_player(db, "alice", "1234")
    get_or_create_user(db, "player1")

    body = client.get("/login").data
    assert b"alice" in body
    assert b"player1" not in body, "a code-less name on the picker is a dead end"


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


# --- the login page must not greet a name that is not on the roster ---

def test_unknown_name_in_the_query_string_is_not_greeted(client, db):
    create_player(db, "alice", "1234")

    body = client.get("/login?name=NotARealName").data
    assert b"NotARealName" not in body, "greeting a nonexistent account with a code prompt"
    assert b"Who&#39;s picking?" in body or b"Who's picking?" in body, "falls back to the picker"


def test_failed_signin_does_not_contradict_its_own_error(client, db):
    create_player(db, "alice", "1234")

    resp = client.post("/login", data={"username": "mallory", "code": "1234"})
    body = resp.data
    assert b"isn&#39;t on the roster" in body or b"isn't on the roster" in body
    assert b"Hi, mallory" not in body, "error says the name is unknown; greeting says otherwise"


def test_a_real_name_is_still_greeted(client, db):
    create_player(db, "alice", "1234")

    body = client.get("/login?name=alice").data
    assert b"Hi, alice" in body
    assert b"code" in body.lower()


def test_greeting_uses_the_roster_spelling_not_the_url(client, db):
    """The roster is matched case-insensitively, so echo the canonical name."""
    create_player(db, "Alex", "1234")

    body = client.get("/login?name=aLeX").data
    assert b"Hi, Alex" in body
    assert b"aLeX" not in body
