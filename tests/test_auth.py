"""Tests for PIN-based sign-in: claiming a name, verifying, and admin reset.

Runs against SQLite by default. Set TEST_DATABASE_URL to a PostgreSQL URL
to run the same suite against Postgres (as used on Render + Neon).
"""

import os

import pytest

import elogim.data as data
from elogim.data import (
    clear_user_pin,
    get_db,
    get_or_create_user,
    init_db,
    set_user_pin,
    verify_user_pin,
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


@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _login(client, username, pin):
    return client.post("/login", data={"username": username, "pin": pin})


def _pin_hash(db, username):
    row = db.execute(
        "SELECT pin_hash FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    return row["pin_hash"] if row else None


# --- data layer ---

def test_set_pin_stores_hash_not_plaintext(db):
    alice = get_or_create_user(db, "alice")
    set_user_pin(db, alice["id"], "1234")
    stored = _pin_hash(db, "alice")
    assert stored and "1234" not in stored


def test_verify_pin(db):
    alice = get_or_create_user(db, "alice")
    set_user_pin(db, alice["id"], "1234")
    alice = get_or_create_user(db, "alice")  # re-read with pin_hash
    assert verify_user_pin(alice, "1234")
    assert not verify_user_pin(alice, "9999")


def test_pin_too_short_rejected(db):
    alice = get_or_create_user(db, "alice")
    with pytest.raises(ValueError):
        set_user_pin(db, alice["id"], "12")


def test_clear_user_pin(db):
    alice = get_or_create_user(db, "alice")
    set_user_pin(db, alice["id"], "1234")
    assert clear_user_pin(db, "alice")
    assert _pin_hash(db, "alice") is None
    assert not clear_user_pin(db, "nobody")


# --- login flow ---

def test_first_signin_claims_name_with_pin(client, db):
    resp = _login(client, "alice", "1234")
    assert resp.status_code == 302
    assert _pin_hash(db, "alice")


def test_correct_pin_signs_in(client, db):
    _login(client, "alice", "1234")
    client.post("/logout")
    resp = _login(client, "alice", "1234")
    assert resp.status_code == 302


def test_wrong_pin_rejected(client, db):
    _login(client, "alice", "1234")
    client.post("/logout")
    resp = _login(client, "alice", "9999")
    assert resp.status_code == 200
    assert b"PIN" in resp.data
    with client.session_transaction() as sess:
        assert "user_id" not in sess


def test_short_pin_rejected_at_signup(client, db):
    resp = _login(client, "alice", "12")
    assert resp.status_code == 200
    with client.session_transaction() as sess:
        assert "user_id" not in sess


def test_legacy_user_without_pin_claims_on_next_signin(client, db):
    # Users created before the PIN feature have no pin_hash; the first
    # sign-in afterwards claims the name.
    get_or_create_user(db, "alice")
    assert _pin_hash(db, "alice") is None
    resp = _login(client, "alice", "1234")
    assert resp.status_code == 302
    assert _pin_hash(db, "alice")
    client.post("/logout")
    resp = _login(client, "alice", "9999")
    assert resp.status_code == 200


def test_admin_can_reset_pin(client, db):
    # ELOGIM_ADMIN_USERS is unset in tests, so every user is an admin.
    _login(client, "alice", "1234")
    client.post("/logout")
    _login(client, "bob", "5678")

    resp = client.post("/reset-pin", data={"username": "alice"})
    assert resp.status_code == 302
    assert _pin_hash(db, "alice") is None

    # alice can now claim a new PIN
    client.post("/logout")
    resp = _login(client, "alice", "4321")
    assert resp.status_code == 302
