"""Signing in must land on the week there is something to do in.

The stored week pointer follows whatever week ESPN names, which by the time
the family sits down is often a slate that is already final. Landing there
shows a page of finished games while the ones they came to pick sit a click
away in the week nav.
"""

import os

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, get_landing_week, init_db, set_setting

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


def _game(db, week, completed, espn_id, home="KC", away="BAL"):
    db.execute(
        """INSERT INTO games (season, week, home_team, away_team, home_score,
                              away_score, completed, espn_id, season_type)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            2026,
            week,
            home,
            away,
            24 if completed else None,
            17 if completed else None,
            1 if completed else 0,
            espn_id,
            1 if week < 0 else 2,
        ),
    )
    db.commit()


def test_walks_past_a_week_whose_games_are_all_final(db):
    _game(db, 1, True, "a")
    _game(db, 2, False, "b")
    assert get_landing_week(db, 2026, 1) == 2


def test_stays_put_while_the_current_week_still_has_games_to_play(db):
    _game(db, 2, True, "a")
    _game(db, 2, False, "b")   # same week, not yet played
    _game(db, 3, False, "c")
    assert get_landing_week(db, 2026, 2) == 2


def test_skips_several_finished_weeks_in_a_row(db):
    for week, espn_id in ((1, "a"), (2, "b"), (3, "c")):
        _game(db, week, True, espn_id)
    _game(db, 4, False, "d")
    assert get_landing_week(db, 2026, 1) == 4


def test_never_walks_backwards(db):
    """A game that never gets a final score — postponed, or dropped by ESPN —
    must not strand everyone in a week from a month ago."""
    _game(db, 1, False, "stuck")
    _game(db, 3, False, "b")
    assert get_landing_week(db, 2026, 3) == 3


def test_stops_at_the_last_week_we_hold_when_the_season_is_all_played(db):
    _game(db, 1, True, "a")
    _game(db, 2, True, "b")
    assert get_landing_week(db, 2026, 1) == 2


def test_a_preseason_pointer_lands_on_week_one(db):
    _game(db, -2, False, "pre")
    _game(db, 1, False, "reg")
    assert get_landing_week(db, 2026, -2) == 1


def test_falls_back_to_the_pointer_when_there_are_no_games_at_all(db):
    assert get_landing_week(db, 2026, 5) == 5


def test_signing_in_lands_on_the_upcoming_slate(db, monkeypatch):
    """End to end: the pointer says the finished week, the page shows the
    pickable one."""
    monkeypatch.setattr("elogim.app._sync_if_stale", lambda *a, **k: None)

    _game(db, 1, True, "done")
    _game(db, 2, False, "upcoming", home="HOU", away="LV")
    set_setting(db, "current_week", "1")
    db.commit()

    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        conn = get_db()
        user = create_player(conn, "alex", "1234")
        conn.close()
        with c.session_transaction() as sess:
            sess["user_id"] = user["id"]
            sess["epoch"] = 0
        resp = c.get("/", follow_redirects=True)
        assert resp.status_code == 200
        body = resp.data.decode()

    assert "Week 2" in body
    assert "HOU" in body
    # The finished week is still one click away in the nav, just not where
    # we drop people.
    assert 'href="/week/1"' in body
    assert user is not None


def test_an_explicit_week_url_is_still_taken_literally(db, monkeypatch):
    """Otherwise the week nav could never reach a completed week."""
    monkeypatch.setattr("elogim.app._sync_if_stale", lambda *a, **k: None)

    _game(db, 1, True, "done")
    _game(db, 2, False, "upcoming")
    set_setting(db, "current_week", "1")
    db.commit()

    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        conn = get_db()
        with c.session_transaction() as sess:
            sess["user_id"] = create_player(conn, "alex", "1234")["id"]
        conn.close()
        body = c.get("/week/1").data.decode()

    assert "Week 1" in body


def test_a_preseason_url_redirects_home(db, monkeypatch):
    monkeypatch.setattr("elogim.app._sync_if_stale", lambda *a, **k: None)
    _game(db, 1, False, "reg")
    set_setting(db, "current_week", "1")
    db.commit()

    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        conn = get_db()
        with c.session_transaction() as sess:
            sess["user_id"] = create_player(conn, "alex", "1234")["id"]
        conn.close()
        resp = c.get("/week/-2")

    assert resp.status_code == 302
    assert resp.headers["Location"].endswith("/")
