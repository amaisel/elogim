"""A player must be able to change their own sign-in code.

Codes are stored only as hashes, so whoever sets one is the last person who
can read it. Without a self-service route the admin who creates an account is
permanently the keeper of that player's code.
"""

import os

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, init_db, verify_user_code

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


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.setattr("elogim.app._sync_if_stale", lambda *a, **k: None)
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _sign_in(client, db, name="alex", code="1234"):
    user = create_player(db, name, code)
    resp = client.post("/login", data={"username": name, "code": code})
    assert resp.status_code == 302, resp.data
    return user


def _hash_of(db, user_id):
    return db.execute("SELECT pin_hash FROM users WHERE id = ?", (user_id,)).fetchone()["pin_hash"]


def test_a_player_can_change_their_own_code(db, client):
    user = _sign_in(client, db)

    resp = client.post("/account/code", data={"current_code": "1234", "new_code": "5678"})
    assert resp.status_code == 302

    row = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    assert verify_user_code(row, "5678")
    assert not verify_user_code(row, "1234")


def test_changing_your_code_does_not_sign_you_out(db, client):
    """set_user_code bumps session_epoch to sign out every other device --
    including, without care, the session that asked for the change."""
    _sign_in(client, db)
    client.post("/account/code", data={"current_code": "1234", "new_code": "5678"})

    # Still signed in: the landing page renders rather than bouncing to /login.
    resp = client.get("/")
    assert resp.status_code == 200, "the player was signed out by their own change"


def test_other_devices_are_signed_out_by_a_code_change(db, client):
    """The reason to change a code is usually that someone else has it."""
    from elogim.app import app

    user = _sign_in(client, db)

    other = app.test_client()
    with other.session_transaction() as sess:
        sess["user_id"] = user["id"]
        sess["epoch"] = 0
    assert other.get("/").status_code == 200

    client.post("/account/code", data={"current_code": "1234", "new_code": "5678"})
    assert other.get("/").status_code == 302, "the other device kept access"


def test_the_current_code_is_required(db, client):
    """An open session on a borrowed phone is already enough to make picks as
    its owner. It must not also be enough to take the account for good."""
    user = _sign_in(client, db)
    before = _hash_of(db, user["id"])

    client.post("/account/code", data={"current_code": "0000", "new_code": "5678"})

    row = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    assert verify_user_code(row, "1234"), "the code changed without the current one"
    assert not verify_user_code(row, "5678")
    assert _hash_of(db, user["id"]) == before


def test_a_wrong_current_code_counts_toward_the_lockout(db, client):
    """Otherwise an open session is an unthrottled run at a 4-digit code."""
    user = _sign_in(client, db)

    client.post("/account/code", data={"current_code": "0000", "new_code": "5678"})
    attempts = db.execute(
        "SELECT failed_attempts FROM users WHERE id = ?", (user["id"],)
    ).fetchone()["failed_attempts"]
    assert attempts == 1


def test_a_new_code_must_be_four_digits(db, client):
    user = _sign_in(client, db)

    for bad in ("12", "12345", "abcd", ""):
        client.post("/account/code", data={"current_code": "1234", "new_code": bad})
        row = db.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        assert verify_user_code(row, "1234"), f"{bad!r} was accepted as a code"


def test_the_control_is_offered_to_everyone_not_just_admins(db, client, monkeypatch):
    """The whole point is that the admin stops being the keeper of the codes."""
    import sys

    for key in ("ELOGIM_ADMIN_USERS", "SECRET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SECRET_KEY", "x" * 32)
    monkeypatch.setenv("ELOGIM_ADMIN_USERS", "someoneelse")
    sys.modules.pop("elogim.app", None)
    import elogim.app as app_module

    monkeypatch.setattr(app_module, "_sync_if_stale", lambda *a, **k: None)
    app_module.app.config["TESTING"] = True
    try:
        with app_module.app.test_client() as c:
            create_player(db, "notanadmin", "1234")
            c.post("/login", data={"username": "notanadmin", "code": "1234"})
            body = c.get("/").data.decode()
        assert 'action="/account/code"' in body
        # ...and they still cannot reach the admin roster control.
        assert 'action="/players/set-code"' not in body
    finally:
        sys.modules.pop("elogim.app", None)


def test_the_result_is_reported_back_on_the_page(db, client):
    """flash() + category_filter is easy to get subtly wrong, and a code
    change that silently appears to do nothing is worse than no button."""
    _sign_in(client, db)

    body = client.post(
        "/account/code",
        data={"current_code": "0000", "new_code": "5678"},
        follow_redirects=True,
    ).data.decode()
    assert "Wrong code." in body
    # The disclosure has to be open, or the message renders inside a
    # collapsed <details> where nobody sees it.
    assert "<details class=\"code-change\" open>" in body

    body = client.post(
        "/account/code",
        data={"current_code": "1234", "new_code": "5678"},
        follow_redirects=True,
    ).data.decode()
    assert "Code changed." in body


def test_a_flashed_message_does_not_persist_to_the_next_page_view(db, client):
    _sign_in(client, db)
    client.post(
        "/account/code",
        data={"current_code": "1234", "new_code": "5678"},
        follow_redirects=True,
    )
    assert "Code changed." not in client.get("/").data.decode()
