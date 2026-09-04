"""Session cookie flags. Sign-in itself is covered in test_email_login.py."""

import os

import pytest

import elogim.data as data
from elogim.data import get_db, init_db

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
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_session_cookie_is_samesite_lax(client, db):
    from elogim.app import app

    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
