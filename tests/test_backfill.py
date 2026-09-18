"""Tests for the Elo backfill bootstrap.

Runs against SQLite by default. Set TEST_DATABASE_URL to a PostgreSQL URL
to run the same suite against Postgres (as used on Render + Neon).
"""

import os

import pytest

import elogim.backfill as backfill
import elogim.data as data
from elogim.data import get_db, init_db
from elogim.elo import regress_to_mean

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


def test_backfill_db_applies_between_season_reversion(db, monkeypatch):
    """Bootstrapped ratings must be regressed 1/3 toward 1500: the DB starts
    directly in the new season, so advance_week never applies the rollover."""
    end_of_season = {"SEA": 1755.0, "KC": 1600.0, "NE": 1400.0}
    monkeypatch.setattr(backfill, "run_backfill", lambda: dict(end_of_season))

    backfill.backfill_db()

    conn = get_db()
    for team, raw_elo in end_of_season.items():
        row = conn.execute("SELECT elo FROM teams WHERE abbr = ?", (team,)).fetchone()
        assert row["elo"] == pytest.approx(regress_to_mean(raw_elo))
    conn.close()


def test_replay_538_covers_every_modern_franchise():
    """Every current NFL team must survive the historical replay.

    The 538 CSV uses some abbreviations that differ from ours; any that
    HIST_TEAM_MAP fails to translate are silently dropped by the
    `if mapped in NFL_TEAMS` filter, and that franchise then enters the
    nflverse leg at a flat 1500 with a century of history discarded.
    """
    from elogim.data import NFL_TEAMS

    ratings = backfill.replay_538_csv()
    missing = sorted(set(NFL_TEAMS) - set(ratings))
    assert missing == [], f"franchises dropped from the historical replay: {missing}"
