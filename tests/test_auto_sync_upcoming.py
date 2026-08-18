"""The sync paths must pull the UPCOMING week, not just the current one.

`/sync` syncs whatever week ESPN currently names. On kickoff day that is
usually a slate which is already final, so the week people actually need to
pick would never appear on its own. Every sync now also pulls the next
week's schedule.
"""

import os

import pytest

import elogim.data as data
from elogim.data import get_db, init_db
from elogim.weeks import next_week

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


# --- the mapping itself ---

@pytest.mark.parametrize(
    "week,expected",
    [
        (-4, -3),   # Hall of Fame -> Preseason 1
        (-3, -2),
        (-2, -1),   # Preseason 2 -> Preseason 3
        (-1, 1),    # preseason ends -> regular Week 1, skipping the unused 0
        (1, 2),
        (17, 18),
        (18, 19),   # Week 18 -> Wild Card
        (21, 22),
        (22, 23),   # Pro Bowl -> Super Bowl
        (23, None), # nothing after the Super Bowl
    ],
)
def test_next_week(week, expected):
    assert next_week(week) == expected


def test_next_week_never_returns_the_unused_week_zero():
    assert all(next_week(w) != 0 for w in range(-4, 24))


# --- the sync path pulls it ---

def test_sync_also_fetches_the_upcoming_week(db, monkeypatch):
    """The whole point: an admin should not have to fetch a week by hand to
    make the next slate pickable."""
    import elogim.espn as espn

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        return [{
            "espn_id": f"{season_type}-{week}-1",
            "home_team": "KC", "away_team": "BAL",
            "home_score": None, "away_score": None,
            "kickoff": "2026-08-21T00:00Z", "status": "STATUS_SCHEDULED",
            "neutral": False, "season_type": season_type,
        }]

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 1)
    )

    from elogim.app import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        with c.session_transaction() as s:
            from elogim.data import create_player
            conn = get_db()
            s["user_id"] = create_player(conn, "alex", "1234")["id"]
            conn.close()
        resp = c.post("/sync")
        assert resp.status_code == 200, resp.data

    # ESPN preseason week 3 is internal -2; the upcoming week is -1,
    # which is ESPN preseason week 4.
    assert (3, 1) in fetched, "current week not synced"
    assert (4, 1) in fetched, "upcoming week not synced -- this is the bug"

    weeks = {r["week"] for r in db.execute("SELECT DISTINCT week FROM games").fetchall()}
    assert {-2, -1} <= weeks
    # The earlier preseason weeks arrive too — this database held no games,
    # so they counted as unfinished and were backfilled. See
    # tests/test_sync_catchup.py for that behaviour on its own terms.
    assert weeks == {-4, -3, -2, -1}


def test_a_failure_on_the_upcoming_week_does_not_fail_the_sync(db, monkeypatch):
    """The current week's scores matter more than next week's schedule."""
    import elogim.espn as espn

    def fake_fetch(season, week, season_type=2, timeout=15):
        if week == 4:
            raise RuntimeError("ESPN is having a moment")
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 1)
    )

    from elogim.app import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        with c.session_transaction() as s:
            from elogim.data import create_player
            conn = get_db()
            s["user_id"] = create_player(conn, "alex", "1234")["id"]
            conn.close()
        assert c.post("/sync").status_code == 200
