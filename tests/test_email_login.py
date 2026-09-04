"""Email sign-in: a 6-digit code, then a name if the address is new.

With no SMTP_PASSWORD the code is written to the server log so local play
and this suite work without a mailbox. Production sets SMTP_USERNAME and
SMTP_PASSWORD and emails the digits instead.
"""

import logging
import os
import re

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, init_db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = [
    "picks",
    "model_predictions",
    "elo_history",
    "games",
    "users",
    "settings",
    "teams",
]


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
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.delenv("SMTP_USERNAME", raising=False)
    monkeypatch.delenv("BREVO_API_KEY", raising=False)
    monkeypatch.setattr("elogim.app._sync_if_stale", lambda *a, **k: None)
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _code_from_logs(caplog):
    for rec in caplog.records:
        match = re.search(r"sign-in code for \S+: (\d{6})", rec.getMessage())
        if match:
            return match.group(1)
    raise AssertionError(f"no sign-in code in logs: {[r.getMessage() for r in caplog.records]}")


def test_the_login_page_asks_for_an_email(client):
    body = client.get("/login").data.decode()
    assert 'name="email"' in body
    assert "Who's picking?" not in body
    assert "4-digit" not in body.lower()


def test_an_unknown_email_does_not_create_a_player(client, db, caplog):
    caplog.set_level(logging.INFO)
    client.post("/login", data={"email": "new@example.test"})
    assert db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 0
    assert _code_from_logs(caplog)


def test_a_new_email_asks_for_a_name_after_the_code(client, caplog):
    caplog.set_level(logging.INFO)
    client.post("/login", data={"email": "new@example.test"})
    code = _code_from_logs(caplog)

    body = client.post("/login", data={"email": "new@example.test", "code": code}).data.decode()

    assert 'name="username"' in body
    assert "call you" in body.lower() or "name" in body.lower()


def test_naming_yourself_creates_the_player_and_signs_in(client, db, caplog):
    caplog.set_level(logging.INFO)
    client.post("/login", data={"email": "new@example.test"})
    code = _code_from_logs(caplog)
    client.post("/login", data={"email": "new@example.test", "code": code})

    resp = client.post(
        "/login",
        data={"email": "new@example.test", "username": "alex"},
    )

    assert resp.status_code == 302
    row = db.execute("SELECT username, email FROM users").fetchone()
    assert row["username"] == "alex"
    assert row["email"] == "new@example.test"
    with client.session_transaction() as sess:
        assert "user_id" in sess


def test_a_returning_email_signs_in_without_asking_for_a_name(client, db, caplog):
    create_player(db, "alex", "alex@example.test")
    caplog.set_level(logging.INFO)
    client.post("/login", data={"email": "alex@example.test"})
    code = _code_from_logs(caplog)

    resp = client.post("/login", data={"email": "alex@example.test", "code": code})

    assert resp.status_code == 302
    with client.session_transaction() as sess:
        assert "user_id" in sess
    assert db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 1


def test_a_wrong_code_is_rejected(client, caplog):
    caplog.set_level(logging.INFO)
    client.post("/login", data={"email": "new@example.test"})
    _code_from_logs(caplog)

    body = client.post(
        "/login", data={"email": "new@example.test", "code": "000000"}
    ).data.decode()

    with client.session_transaction() as sess:
        assert "user_id" not in sess
    assert "wrong" in body.lower() or "code" in body.lower()


def test_an_invalid_email_is_rejected_without_a_code(client, db, caplog):
    caplog.set_level(logging.INFO)
    body = client.post("/login", data={"email": "not-an-email"}).data.decode()
    assert db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 0
    with pytest.raises(AssertionError):
        _code_from_logs(caplog)
    assert "email" in body.lower()


def test_a_taken_name_is_rejected(client, db, caplog):
    create_player(db, "alex", "alex@example.test")
    caplog.set_level(logging.INFO)
    client.post("/login", data={"email": "new@example.test"})
    code = _code_from_logs(caplog)
    client.post("/login", data={"email": "new@example.test", "code": code})

    body = client.post(
        "/login",
        data={"email": "new@example.test", "username": "ALEX"},
    ).data.decode()

    assert db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 1
    assert "already" in body.lower() or "taken" in body.lower() or "roster" in body.lower()


def test_the_code_is_hashed_in_the_session_not_stored_plain(client, caplog):
    caplog.set_level(logging.INFO)
    client.post("/login", data={"email": "new@example.test"})
    code = _code_from_logs(caplog)
    with client.session_transaction() as sess:
        assert sess.get("otp_digest")
        assert code not in str(list(sess.values()))
        assert sess["pending_email"] == "new@example.test"


def test_emails_are_compared_case_insensitively(client, db, caplog):
    create_player(db, "alex", "alex@example.test")
    caplog.set_level(logging.INFO)
    client.post("/login", data={"email": "Alex@Example.Test"})
    code = _code_from_logs(caplog)

    resp = client.post("/login", data={"email": "Alex@Example.Test", "code": code})
    assert resp.status_code == 302


def test_a_failed_send_still_asks_for_the_code(client, monkeypatch, caplog):
    """Render's free tier blocks SMTP, so Gmail never gets the message.
    The digits still have to land in the session (and the log) or nobody
    can sign in."""
    import smtplib

    monkeypatch.setenv("SMTP_USERNAME", "n4l@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "not-used")
    caplog.set_level(logging.INFO)

    def boom(*args, **kwargs):
        raise OSError("timed out")

    monkeypatch.setattr(smtplib, "SMTP", boom)

    body = client.post("/login", data={"email": "new@example.test"}).data.decode()
    code = _code_from_logs(caplog)

    assert "check your email" in body.lower()
    with client.session_transaction() as sess:
        assert sess["pending_email"] == "new@example.test"
        assert sess.get("otp_digest")

    resp = client.post("/login", data={"email": "new@example.test", "code": code})
    assert b"username" in resp.data or b"call you" in resp.data.lower()
