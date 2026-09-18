"""Between-season Elo reversion must fire exactly once per season, whatever
moves the app into that season.

Two ways it went wrong before:

  * `advance_week` rolled the season over from an *unsynced* week 23 — zero
    games trivially satisfies the "no incomplete games" check — regressing
    all 32 teams before the Super Bowl had even been played.
  * The ESPN sync paths write `current_season` directly, bypassing
    `advance_week` entirely, so a season could roll over with no reversion
    at all.
"""

import os

import pytest

import elogim.data as data
from elogim.data import (
    advance_week,
    apply_season_reversion,
    get_current_season_week,
    get_db,
    get_setting,
    init_db,
    set_current_season_week,
    set_setting,
)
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


def _set_elo(db, abbr, elo):
    db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (elo, abbr))
    db.commit()


def _elo(db, abbr):
    return db.execute("SELECT elo FROM teams WHERE abbr = ?", (abbr,)).fetchone()["elo"]


def _set_current(db, season, week):
    set_setting(db, "current_season", str(season))
    set_setting(db, "current_week", str(week))
    db.commit()


def _completed_game(db, season, week, season_type=3):
    row = db.execute(
        """INSERT INTO games (season, week, home_team, away_team, home_score,
                              away_score, completed, season_type)
           VALUES (?, ?, 'KC', 'BAL', 27, 20, 1, ?) RETURNING id""",
        (season, week, season_type),
    ).fetchone()
    db.commit()
    return row["id"]


# --- item 1: an unsynced week 23 must not roll the season over ---

def test_advance_refuses_at_an_unsynced_super_bowl_week(db):
    """Week 23 with no games at all is 'the Super Bowl has not been synced',
    not 'the season is over'. The sync paths set current_week = 23 as soon as
    ESPN reports postseason week 5 — i.e. during Super Bowl week."""
    _set_elo(db, "KC", 1650.0)
    _set_current(db, 2026, 23)

    with pytest.raises(ValueError, match="[Ss]ync"):
        advance_week(db)

    assert get_current_season_week(db) == (2026, 23)
    assert _elo(db, "KC") == 1650.0


def test_advance_rolls_over_after_a_played_super_bowl(db):
    _set_elo(db, "KC", 1650.0)
    _completed_game(db, 2026, 23)
    _set_current(db, 2026, 23)

    advance_week(db)

    assert get_current_season_week(db) == (2027, 1)
    assert _elo(db, "KC") == pytest.approx(regress_to_mean(1650.0))


# --- item 2: reversion is tied to the season transition, not to one path ---

def test_sync_path_season_change_applies_reversion(db):
    """The ESPN sync paths bypass advance_week entirely; moving the pointer
    into a new season must still regress ratings."""
    _set_elo(db, "KC", 1650.0)
    _set_current(db, 2026, 18)
    set_setting(db, "elo_reverted_for_season", "2026")
    db.commit()

    set_current_season_week(db, 2027, 1)

    assert _elo(db, "KC") == pytest.approx(regress_to_mean(1650.0))
    assert get_current_season_week(db) == (2027, 1)


def test_reversion_is_idempotent_within_a_season(db):
    _set_elo(db, "KC", 1650.0)
    _set_current(db, 2026, 18)
    set_setting(db, "elo_reverted_for_season", "2026")
    db.commit()

    set_current_season_week(db, 2027, 1)
    once = _elo(db, "KC")
    # Later syncs during the same season must not regress again.
    set_current_season_week(db, 2027, 5)
    set_current_season_week(db, 2027, 9)
    assert _elo(db, "KC") == pytest.approx(once)
    assert apply_season_reversion(db, 2027) is False


def test_existing_database_is_marked_so_it_does_not_double_revert(db):
    """A production DB bootstrapped by backfill already carries regressed
    ratings. init_db must mark the current season as done, or the first sync
    after deploying this change would regress a second time."""
    assert get_setting(db, "elo_reverted_for_season") is not None
    _set_elo(db, "KC", 1650.0)
    season, _ = get_current_season_week(db)
    set_current_season_week(db, season, 5)
    assert _elo(db, "KC") == 1650.0
