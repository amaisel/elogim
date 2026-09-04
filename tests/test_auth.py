"""Email roster: creating players, listing them, and the bootstrap CLI."""

import os

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, init_db, list_players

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


def test_create_player_stores_the_email(db):
    alice = create_player(db, "alice", "alice@example.test")
    row = db.execute("SELECT username, email FROM users WHERE id = ?", (alice["id"],)).fetchone()
    assert row["username"] == "alice"
    assert row["email"] == "alice@example.test"


def test_create_player_rejects_duplicate_name(db):
    create_player(db, "alice", "alice@example.test")
    with pytest.raises(ValueError):
        create_player(db, "ALICE", "other@example.test")


def test_create_player_rejects_duplicate_email(db):
    create_player(db, "alice", "shared@example.test")
    with pytest.raises(ValueError, match="email"):
        create_player(db, "bob", "SHARED@example.test")


@pytest.mark.parametrize("bad", ["", "   ", "<script>", "x" * 25])
def test_create_player_rejects_bad_names(db, bad):
    with pytest.raises(ValueError):
        create_player(db, bad, "ok@example.test")


def test_list_players(db):
    create_player(db, "bob", "bob@example.test")
    create_player(db, "alice", "alice@example.test")
    names = [p["username"] for p in list_players(db)]
    assert names == ["alice", "bob"]


def test_anonymous_request_redirects_to_login(client, db):
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


def test_login_page_has_no_invite_code_field(client, db):
    resp = client.get("/login")
    assert b"invite_code" not in resp.data


def test_roster_cli_creates_player(db, capsys):
    from elogim.roster import main

    assert main(["alice", "alice@example.test"]) == 0
    row = db.execute("SELECT email FROM users WHERE username = ?", ("alice",)).fetchone()
    assert row["email"] == "alice@example.test"


def test_roster_cli_rejects_a_taken_name(db):
    from elogim.roster import main

    create_player(db, "alice", "alice@example.test")
    assert main(["alice", "other@example.test"]) == 1


def test_roster_cli_lists_players(db, capsys):
    from elogim.roster import main

    create_player(db, "alice", "alice@example.test")
    assert main(["--list"]) == 0
    out = capsys.readouterr().out
    assert "alice" in out
    assert "alice@example.test" in out
