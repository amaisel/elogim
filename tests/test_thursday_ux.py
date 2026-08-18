"""Coverage for the fixes that make a live family test usable.

- an admin can reach an UPCOMING week (one with no games yet)
- kickoffs carry a machine-readable UTC timestamp for client-side localising
- an empty allowlist does not make everyone an admin on a real deploy
- the empty state does not print "Week -2"
"""

import os
import sys

import pytest

import elogim.data as data
from elogim.data import get_db, get_or_create_user, init_db, set_setting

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


PRESEASON_OPENER = {
    "espn_id": "401800001",
    "home_team": "HOU",
    "away_team": "LV",
    "home_score": None,
    "away_score": None,
    # The real Aug 20 2026 opener: 8:00 PM US Eastern, stored in UTC.
    "kickoff": "2026-08-21T00:00Z",
    "status": "STATUS_SCHEDULED",
    "neutral": False,
    "season_type": 1,
}


@pytest.fixture
def client(db, monkeypatch):
    def fake_fetch(season, week, season_type=2, timeout=15):
        # Only ESPN preseason week 3 (internal -2) has Thursday's slate.
        if (week, season_type) != (3, 1):
            return []
        return [dict(PRESEASON_OPENER)]

    import elogim.espn as espn

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)

    from elogim.app import app

    app.config["TESTING"] = True
    alice = get_or_create_user(db, "alice")
    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        yield c


def test_admin_can_fetch_a_week_that_has_no_games_yet(db, client):
    """/sync now reaches the upcoming slate on its own, but this route stays
    as the admin escape hatch for any week /sync will not pull."""
    set_setting(db, "current_week", "-3")
    db.commit()

    # Before: internal week -2 is absent from the nav, because the nav only
    # lists weeks that already have games.
    assert b'href="/week/-2"' not in client.get("/").data

    resp = client.post("/sync-week/-2")
    assert resp.status_code == 200
    assert resp.get_json()["inserted"] == 1

    row = db.execute(
        "SELECT week, season_type FROM games WHERE espn_id = ?", ("401800001",)
    ).fetchone()
    assert row["week"] == -2
    assert row["season_type"] == 1

    # After: reachable from the week nav, and the games are pickable.
    body = client.get("/").data
    assert b'href="/week/-2"' in body
    assert b"slider-" in client.get("/week/-2").data


def test_sync_week_stores_model_predictions(db, client):
    """Otherwise the model-comparison tiles are empty for exactly the week
    the family is about to pick."""
    client.post("/sync-week/-2")

    gid = db.execute(
        "SELECT id FROM games WHERE espn_id = ?", ("401800001",)
    ).fetchone()["id"]
    count = db.execute(
        "SELECT COUNT(*) AS c FROM model_predictions WHERE game_id = ?", (gid,)
    ).fetchone()["c"]
    assert count > 0


def test_sync_week_rejects_a_week_outside_the_season(db, client):
    resp = client.post("/sync-week/99")
    assert resp.status_code == 400
    resp = client.post("/sync-week/0")
    assert resp.status_code == 400


def test_page_offers_exactly_one_sync_control(db, client):
    """Two buttons that both said "get games from ESPN" made the admin pick
    between them; /sync now covers every week they were choosing among."""
    body = client.get("/").data.decode()
    assert 'id="sync-btn"' in body
    assert body.count("<button") == body.count("</button>")
    assert 'id="sync-week-select"' not in body
    assert "syncSpecificWeek" not in body
    assert ">Fetch<" not in body


def test_kickoff_carries_an_iso_utc_timestamp_for_the_browser(db, client):
    """The server renders UTC, which shows Thursday's 8pm ET opener as
    "Fri Aug 21". The raw timestamp lets the browser fix that per-viewer."""
    client.post("/sync-week/-2")
    body = client.get("/week/-2").data.decode()

    assert 'data-kickoff="2026-08-21T00:00Z"' in body
    # The no-JS fallback is still there, and is labelled with its timezone
    # rather than silently claiming the wrong day.
    assert "Fri Aug 21, 12:00 AM UTC" in body


def test_empty_state_names_the_week_in_words(db, client):
    set_setting(db, "current_week", "-2")
    db.commit()
    body = client.get("/week/-2").data.decode()
    assert "No games scheduled for Preseason Week 2." in body
    assert "Week -2" not in body


def _fresh_app(monkeypatch, **env):
    """Re-import elogim.app so module-level env reads take effect."""
    for key in ("ELOGIM_ADMIN_USERS", "SECRET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    sys.modules.pop("elogim.app", None)
    import elogim.app as app_module

    return app_module


@pytest.fixture(autouse=True)
def _evict_app_module():
    yield
    # Any test here that re-imported elogim.app must not leave a
    # differently-configured copy cached for the next test file.
    sys.modules.pop("elogim.app", None)


def _is_admin(db, app_module):
    app_module.app.config["TESTING"] = True
    alice = get_or_create_user(db, "alice")
    with app_module.app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        # /advance is admin-gated and returns 403 for non-admins; a real
        # admin gets past the gate and fails later on its own merits.
        return c.post("/advance").status_code != 403


def test_blank_allowlist_still_means_everyone_when_running_locally(db, monkeypatch):
    """No SECRET_KEY and no DATABASE_URL: a dev box. Zero-config still works."""
    app_module = _fresh_app(monkeypatch)
    assert app_module.OPEN_ADMIN is True
    assert _is_admin(db, app_module) is True


def test_blank_allowlist_means_nobody_on_a_production_like_deploy(db, monkeypatch, caplog):
    """render.yaml declares ELOGIM_ADMIN_USERS with sync: false, so it can
    easily end up unset. That must not hand the whole family the buttons
    that reset other people's sign-in codes."""
    with caplog.at_level("WARNING"):
        app_module = _fresh_app(monkeypatch, SECRET_KEY="x" * 32)

    assert app_module.OPEN_ADMIN is False
    assert _is_admin(db, app_module) is False
    assert any("ELOGIM_ADMIN_USERS" in r.message for r in caplog.records)


def test_configured_allowlist_wins_in_both_environments(db, monkeypatch):
    app_module = _fresh_app(monkeypatch, SECRET_KEY="x" * 32, ELOGIM_ADMIN_USERS="Alice")
    assert app_module.OPEN_ADMIN is False
    assert _is_admin(db, app_module) is True


def test_non_admin_cannot_sync_a_specific_week(db, monkeypatch):
    app_module = _fresh_app(monkeypatch, SECRET_KEY="x" * 32, ELOGIM_ADMIN_USERS="someoneelse")
    app_module.app.config["TESTING"] = True
    alice = get_or_create_user(db, "alice")
    with app_module.app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        resp = c.post("/sync-week/-2")
    assert resp.status_code == 403
    assert db.execute("SELECT COUNT(*) AS c FROM games").fetchone()["c"] == 0
