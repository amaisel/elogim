"""Tests for multi-user picks, scoring, and Elo idempotence.

Runs against SQLite by default. Set TEST_DATABASE_URL to a PostgreSQL URL
to run the same suite against Postgres (as used on Render + Neon):

    TEST_DATABASE_URL=postgresql://user:pass@localhost/elogim_test pytest
"""

import os
import sqlite3

import pytest

import elogim.data as data
from elogim.data import (
    enter_score,
    get_db,
    get_leaderboard,
    get_or_create_user,
    get_scoreboard,
    get_week_games,
    init_db,
    make_pick,
)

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


def test_get_or_create_user(db):
    u1 = get_or_create_user(db, "alice")
    u2 = get_or_create_user(db, "alice")
    assert u1["id"] == u2["id"]
    u3 = get_or_create_user(db, "ALICE")  # case-insensitive
    assert u3["id"] == u1["id"]
    u4 = get_or_create_user(db, "bob")
    assert u4["id"] != u1["id"]


def test_username_validation(db):
    with pytest.raises(ValueError):
        get_or_create_user(db, "")
    with pytest.raises(ValueError):
        get_or_create_user(db, "x" * 25)
    with pytest.raises(ValueError):
        get_or_create_user(db, "<script>")


def test_picks_are_per_user(db):
    alice = get_or_create_user(db, "alice")
    bob = get_or_create_user(db, "bob")
    gid = _add_game(db)

    make_pick(db, alice["id"], gid, 0.8)
    make_pick(db, bob["id"], gid, 0.3)

    games_a = get_week_games(db, 2026, 1, alice["id"])
    games_b = get_week_games(db, 2026, 1, bob["id"])
    assert games_a[0]["user_pick"] == "KC"
    assert games_a[0]["user_home_prob"] == 0.8
    assert games_b[0]["user_pick"] == "BAL"
    assert games_b[0]["user_home_prob"] == 0.3


def test_repicking_replaces(db):
    alice = get_or_create_user(db, "alice")
    gid = _add_game(db)
    make_pick(db, alice["id"], gid, 0.8)
    make_pick(db, alice["id"], gid, 0.2)
    count = db.execute("SELECT COUNT(*) AS c FROM picks").fetchone()["c"]
    assert count == 1
    games = get_week_games(db, 2026, 1, alice["id"])
    assert games[0]["user_pick"] == "BAL"


def test_pick_locked_game_rejected(db):
    alice = get_or_create_user(db, "alice")
    gid = _add_game(db)
    enter_score(db, gid, 21, 14)
    with pytest.raises(ValueError, match="locked"):
        make_pick(db, alice["id"], gid, 0.9)


def test_scoreboard_and_leaderboard(db):
    alice = get_or_create_user(db, "alice")
    bob = get_or_create_user(db, "bob")
    gid = _add_game(db)

    make_pick(db, alice["id"], gid, 0.9)  # home, confident
    make_pick(db, bob["id"], gid, 0.4)  # away, mild
    enter_score(db, gid, 28, 14)  # home wins

    sb_a = get_scoreboard(db, 2026, alice["id"])
    sb_b = get_scoreboard(db, 2026, bob["id"])
    assert sb_a["user_correct"] == 1
    assert sb_a["user_points"] == pytest.approx(24.0)  # 25 - 100*(0.9-1)^2
    assert sb_b["user_correct"] == 0
    assert sb_b["user_points"] == pytest.approx(-11.0)  # 25 - 100*(0.4-1)^2

    board = get_leaderboard(db, 2026)
    assert [p["username"] for p in board] == ["alice", "bob"]
    assert board[0]["points"] == pytest.approx(24.0)
    assert board[1]["correct"] == 0
    assert board[1]["picks"] == 1


def test_locked_game_reveals_all_picks(db):
    alice = get_or_create_user(db, "alice")
    bob = get_or_create_user(db, "bob")
    gid = _add_game(db)
    make_pick(db, alice["id"], gid, 0.8)
    make_pick(db, bob["id"], gid, 0.3)

    # Before lock: no picks revealed
    games = get_week_games(db, 2026, 1, alice["id"])
    assert games[0]["all_picks"] == []

    enter_score(db, gid, 7, 10)
    games = get_week_games(db, 2026, 1, alice["id"])
    assert {p["username"] for p in games[0]["all_picks"]} == {"alice", "bob"}


def test_elo_update_is_idempotent(db):
    """Re-running the sync Elo pass must not re-apply completed games."""
    from elogim.app import _update_elo_for_completed

    gid = _add_game(db)
    db.execute(
        "UPDATE games SET home_score = 31, away_score = 10, completed = 1 WHERE id = ?",
        (gid,),
    )
    db.commit()

    _update_elo_for_completed(db, 2026, 1)
    elo_after_first = db.execute(
        "SELECT elo FROM teams WHERE abbr = 'KC'"
    ).fetchone()["elo"]
    assert elo_after_first != 1500

    _update_elo_for_completed(db, 2026, 1)
    elo_after_second = db.execute(
        "SELECT elo FROM teams WHERE abbr = 'KC'"
    ).fetchone()["elo"]
    assert elo_after_second == elo_after_first


def test_enter_score_marks_elo_applied(db):
    gid = _add_game(db)
    enter_score(db, gid, 20, 17)
    row = db.execute("SELECT elo_applied FROM games WHERE id = ?", (gid,)).fetchone()
    assert row["elo_applied"] == 1


def test_migration_from_single_user_db(tmp_path, monkeypatch):
    """An old single-user database upgrades cleanly, keeping picks as player1."""
    monkeypatch.setattr(data, "DATABASE_URL", "")  # migration is SQLite-only
    path = tmp_path / "old.db"
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        CREATE TABLE teams (
            abbr TEXT PRIMARY KEY, name TEXT NOT NULL,
            conference TEXT NOT NULL, division TEXT NOT NULL,
            elo REAL NOT NULL DEFAULT 1500
        );
        CREATE TABLE games (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            season INTEGER NOT NULL, week INTEGER NOT NULL,
            home_team TEXT NOT NULL, away_team TEXT NOT NULL,
            home_score INTEGER, away_score INTEGER,
            completed INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id INTEGER NOT NULL,
            picked_team TEXT NOT NULL,
            home_prob REAL NOT NULL DEFAULT 0.5,
            UNIQUE(game_id)
        );
        INSERT INTO teams VALUES ('KC', 'Kansas City Chiefs', 'AFC', 'West', 1600);
        INSERT INTO games (season, week, home_team, away_team, home_score, away_score, completed)
            VALUES (2025, 1, 'KC', 'BAL', 27, 20, 1);
        INSERT INTO picks (game_id, picked_team, home_prob) VALUES (1, 'KC', 0.75);
    """)
    conn.commit()
    conn.close()

    monkeypatch.setattr(data, "DB_PATH", path)
    init_db()

    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE username = 'player1'").fetchone()
    assert user is not None
    pick = conn.execute("SELECT * FROM picks").fetchone()
    assert pick["user_id"] == user["id"]
    assert pick["home_prob"] == 0.75
    # Pre-existing completed games must be marked elo_applied so sync
    # doesn't re-apply their Elo shift.
    game = conn.execute("SELECT elo_applied FROM games").fetchone()
    assert game["elo_applied"] == 1
    conn.close()


def test_postgres_startup_does_not_index_email_before_the_column_exists(monkeypatch):
    """CREATE TABLE IF NOT EXISTS is a no-op on the live Neon database.
    Indexing email in that first statement batch crashes boot with
    UndefinedColumn before ALTER TABLE can add the column."""
    monkeypatch.setattr(data, "DATABASE_URL", "postgresql://example/elogim")
    stmts = data._schema_statements()
    assert not any("idx_users_email" in s for s in stmts)


def test_init_db_drops_users_who_have_no_email(tmp_path, monkeypatch):
    """PIN-era roster rows survived the email-column add. They cannot sign
    in, they block names, and their picks belong to dead accounts."""
    monkeypatch.setattr(data, "DATABASE_URL", "")
    monkeypatch.setattr(data, "DB_PATH", tmp_path / "pin-era.db")
    init_db()
    db = get_db()
    db.execute("INSERT INTO users (username, pin_hash) VALUES ('legacy', 'hash')")
    db.execute(
        "INSERT INTO users (username, email) VALUES ('fresh', 'fresh@example.test')"
    )
    gid = db.execute(
        "INSERT INTO games (season, week, home_team, away_team, completed) "
        "VALUES (2026, 1, 'KC', 'BAL', 0) RETURNING id"
    ).fetchone()["id"]
    legacy_id = db.execute(
        "SELECT id FROM users WHERE username = 'legacy'"
    ).fetchone()["id"]
    fresh_id = db.execute(
        "SELECT id FROM users WHERE username = 'fresh'"
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO picks (user_id, game_id, picked_team, home_prob) "
        "VALUES (?, ?, 'KC', 0.6)",
        (legacy_id, gid),
    )
    db.execute(
        "INSERT INTO picks (user_id, game_id, picked_team, home_prob) "
        "VALUES (?, ?, 'BAL', 0.4)",
        (fresh_id, gid),
    )
    db.commit()
    db.close()

    init_db()

    db = get_db()
    names = [r["username"] for r in db.execute("SELECT username FROM users").fetchall()]
    assert names == ["fresh"]
    leftover = db.execute("SELECT user_id FROM picks").fetchall()
    assert [p["user_id"] for p in leftover] == [fresh_id]
    db.close()
