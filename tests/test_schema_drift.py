"""Every column has to reach a database that already exists.

The frozen model line (pregame_home_prob / pregame_spread) shipped in the
CREATE TABLE for games and in the SQLite migration, but not in the PostgreSQL
one. CREATE TABLE IF NOT EXISTS does nothing to a table that is already there,
so the deployed Neon database never gained the columns: every SQLite copy and
the whole test suite were fine while the live sync path was one query away
from failing on an undefined column.

These tests fail on the same mistake, in either engine.
"""

import os
import re
import sqlite3

import pytest

from elogim import data
from elogim.data import ADDED_COLUMNS, ORIGINAL_COLUMNS, get_db, init_db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")


def _declared_columns(table: str) -> list[str]:
    """Column names from the CREATE TABLE statement for `table`."""
    for stmt in data._schema_statements():
        match = re.search(
            rf"CREATE TABLE IF NOT EXISTS {table} \((.*)\)", stmt, re.DOTALL
        )
        if match:
            break
    else:
        raise AssertionError(f"no CREATE TABLE for {table}")

    columns = []
    for line in match.group(1).splitlines():
        line = line.strip().rstrip(",")
        # Skip table-level constraints, which start with a keyword rather
        # than a column name.
        if not line or line.upper().startswith(("UNIQUE", "PRIMARY KEY", "FOREIGN KEY", "CHECK")):
            continue
        columns.append(line.split()[0])
    return columns


@pytest.mark.parametrize("table", sorted(ADDED_COLUMNS))
def test_every_column_is_either_original_or_migrated(table):
    """A column added to the schema needs an in-place add for live databases."""
    migrated = {col for col, _ in ADDED_COLUMNS[table]}
    for col in _declared_columns(table):
        assert col in ORIGINAL_COLUMNS[table] or col in migrated, (
            f"{table}.{col} is in the schema but in neither ORIGINAL_COLUMNS "
            f"nor ADDED_COLUMNS, so existing databases will never get it"
        )


@pytest.mark.parametrize("table", sorted(ADDED_COLUMNS))
def test_migrated_columns_are_really_in_the_schema(table):
    """And the reverse: nothing lingers in the migration list once dropped."""
    declared = set(_declared_columns(table))
    for col, _ in ADDED_COLUMNS[table]:
        assert col in declared, f"{table}.{col} is migrated but no longer declared"


@pytest.mark.skipif(bool(TEST_DATABASE_URL), reason="SQLite-specific migration path")
def test_first_release_database_gains_every_column(tmp_path, monkeypatch):
    """A database created before any of these columns existed catches up."""
    path = tmp_path / "first-release.db"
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
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )"""
    )
    legacy.execute(
        "INSERT INTO games (season, week, home_team, away_team, home_score, "
        "away_score, completed) VALUES (2026, 1, 'SEA', 'NE', 24, 17, 1)"
    )
    legacy.execute("INSERT INTO users (username) VALUES ('oldtimer')")
    legacy.commit()
    legacy.close()

    monkeypatch.setattr(data, "DATABASE_URL", "")
    monkeypatch.setattr(data, "DB_PATH", path)
    init_db()

    db = get_db()
    try:
        for table in ("games", "users"):
            present = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for col in _declared_columns(table):
                assert col in present, f"{table}.{col} missing after migration"
        # The pre-existing row survives, with the frozen line simply unset.
        game = db.execute("SELECT * FROM games WHERE season = 2026").fetchone()
        assert game["pregame_home_prob"] is None
        assert game["pregame_spread"] is None
    finally:
        db.close()


@pytest.mark.skipif(bool(TEST_DATABASE_URL), reason="SQLite-specific migration path")
def test_an_existing_picks_table_gains_the_save_order_columns(tmp_path, monkeypatch):
    """Picks saved before the page sent an edit counter keep their values and
    simply carry no counter, so the next save always replaces them."""
    path = tmp_path / "picks-before-ordering.db"
    monkeypatch.setattr(data, "DATABASE_URL", "")
    monkeypatch.setattr(data, "DB_PATH", path)
    init_db()
    db = get_db()
    db.execute("DROP TABLE picks")
    db.execute(
        """CREATE TABLE picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            game_id INTEGER NOT NULL REFERENCES games(id),
            picked_team TEXT NOT NULL REFERENCES teams(abbr),
            home_prob REAL NOT NULL DEFAULT 0.5,
            UNIQUE(user_id, game_id)
        )"""
    )
    db.execute("INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (1, 1, 'KC', 0.7)")
    db.commit()
    db.close()

    init_db()

    db = get_db()
    try:
        present = {row[1] for row in db.execute("PRAGMA table_info(picks)")}
        assert {"save_client", "save_seq"} <= present
        row = db.execute("SELECT * FROM picks").fetchone()
        assert row["home_prob"] == pytest.approx(0.7)
        assert row["save_client"] is None and row["save_seq"] is None
    finally:
        db.close()
