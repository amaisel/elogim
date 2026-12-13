"""Session hardening: resetting a code must evict that player's devices, and
the session cookie must not ride along on cross-site requests.
"""

import os

import pytest

import elogim.data as data
from elogim.data import authenticate, create_player, get_db, init_db, set_user_code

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


def test_resetting_a_code_signs_that_player_out_everywhere(client, db):
    """Resetting someone's code is the lever you reach for when a device
    should no longer have access. It is useless if the device stays signed
    in on a year-long cookie."""
    alice = create_player(db, "alice", "1234")
    assert client.post("/login", data={"username": "alice", "code": "1234"}).status_code == 302
    assert client.get("/").status_code == 200

    set_user_code(db, alice["id"], "4321")

    resp = client.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_an_ordinary_session_survives_unrelated_code_resets(client, db):
    alice = create_player(db, "alice", "1234")
    bob = create_player(db, "bob", "5678")
    client.post("/login", data={"username": "alice", "code": "1234"})

    set_user_code(db, bob["id"], "9999")

    assert client.get("/").status_code == 200, "resetting bob must not sign alice out"


def test_session_cookie_is_samesite_lax(client, db):
    from elogim.app import app

    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True


def test_signing_in_still_works_after_a_reset(client, db):
    alice = create_player(db, "alice", "1234")
    client.post("/login", data={"username": "alice", "code": "1234"})
    set_user_code(db, alice["id"], "4321")

    assert client.post("/login", data={"username": "alice", "code": "4321"}).status_code == 302
    assert client.get("/").status_code == 200
    assert authenticate(db, "alice", "4321")["username"] == "alice"


def test_pages_cannot_be_framed_by_another_site(client, db):
    """The admin forms (reset a player's code, unlock) act on one click.
    Framed inside another site's page, that click can be stolen."""
    resp = client.get("/login")
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert "frame-ancestors 'none'" in resp.headers.get("Content-Security-Policy", "")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("Referrer-Policy") == "same-origin"


def test_a_failed_sync_does_not_echo_the_exception(client, db, monkeypatch, caplog):
    """A crash inside /sync-week used to return str(e) -- which can carry a
    connection string or SQL -- to whoever clicked, and logged nothing."""
    create_player(db, "alice", "1234")
    client.post("/login", data={"username": "alice", "code": "1234"})

    def boom(*args, **kwargs):
        raise RuntimeError("postgresql://user:hunter2@db.internal/elogim")

    monkeypatch.setattr("elogim.espn.sync_week", boom)
    resp = client.post("/sync-week/3")
    assert resp.status_code == 500
    assert "hunter2" not in resp.get_data(as_text=True)
    assert "hunter2" in caplog.text
