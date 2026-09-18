"""External uptime/cron services drive endpoints with GET.

/sync was POST-only, which no free monitor can be pointed at. It now accepts
GET, but only carrying the sync token -- a tokenless GET must stay inert, or
a crawler or link prefetcher could drive a state change.
"""

import os
import sys

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, init_db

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


@pytest.fixture(autouse=True)
def _evict_app_module():
    yield
    sys.modules.pop("elogim.app", None)


@pytest.fixture
def app_module(monkeypatch):
    """A fresh app whose SYNC_TOKEN is set, as on the real deploy."""
    for key in ("ELOGIM_ADMIN_USERS", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SECRET_KEY", "x" * 32)
    monkeypatch.setenv("ELOGIM_SYNC_TOKEN", "s3cret-token")
    sys.modules.pop("elogim.app", None)
    import elogim.app as mod

    mod.app.config["TESTING"] = True
    return mod


@pytest.fixture
def espn(monkeypatch):
    import elogim.espn as espn_module

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        return []

    monkeypatch.setattr(espn_module, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 1)
    )
    return fetched


def test_a_get_with_the_token_syncs(db, app_module, espn):
    resp = app_module.app.test_client().get("/sync?token=s3cret-token")
    assert resp.status_code == 200, resp.data
    assert resp.get_json()["ok"] is True
    assert espn, "no ESPN call was made -- the sync did not run"


def test_a_get_with_a_bearer_token_syncs(db, app_module, espn):
    """Keeps the token out of the URL, and so out of the monitor's dashboard
    and the host's access logs."""
    resp = app_module.app.test_client().get(
        "/sync", headers={"Authorization": "Bearer s3cret-token"}
    )
    assert resp.status_code == 200, resp.data
    assert espn


def test_a_get_with_a_wrong_token_does_not_sync(db, app_module, espn):
    resp = app_module.app.test_client().get("/sync?token=nope")
    assert resp.status_code == 302  # bounced to /login, never reaching the route
    assert not espn, "a bad token still triggered a sync"


def test_a_signed_in_browser_get_without_the_token_is_inert(db, app_module, espn):
    """A signed-in admin who lands on /sync from the address bar, or whose
    browser prefetches the link, must not silently drive a sync."""
    c = app_module.app.test_client()
    conn = get_db()
    with c.session_transaction() as sess:
        sess["user_id"] = create_player(conn, "alex", "1234")["id"]
        sess["epoch"] = 0
    conn.close()

    resp = c.get("/sync")
    assert resp.status_code == 405
    assert not espn, "a tokenless GET still triggered a sync"


def test_post_still_works_without_a_token_for_a_signed_in_player(db, app_module, espn):
    """The in-page Sync button posts from an ordinary session."""
    c = app_module.app.test_client()
    conn = get_db()
    with c.session_transaction() as sess:
        sess["user_id"] = create_player(conn, "alex", "1234")["id"]
        sess["epoch"] = 0
    conn.close()

    assert c.post("/sync").status_code == 200
    assert espn
