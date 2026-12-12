"""Tests for roster-based sign-in: 4-digit codes, lockout, and admin actions.

Runs against SQLite by default. Set TEST_DATABASE_URL to a PostgreSQL URL
to run the same suite against Postgres (as used on Render + Neon).
"""

import os
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import elogim.data as data
from elogim.data import (
    MAX_FAILED_ATTEMPTS,
    authenticate,
    create_player,
    get_db,
    init_db,
    list_players,
    set_user_code,
    unlock_user,
    verify_user_code,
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


def _stored_hash(db, username):
    row = db.execute(
        "SELECT pin_hash FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    return row["pin_hash"] if row else None


def _set_locked_until(db, username, value):
    db.execute(
        "UPDATE users SET locked_until = ? WHERE LOWER(username) = LOWER(?)",
        (value, username),
    )
    db.commit()


# --- code storage ---

def test_code_is_hashed_not_plaintext(db):
    """The code must be stored as a salted werkzeug hash, never in the clear.

    Checked structurally rather than by substring: a random hash contains the
    4-character code by chance often enough to make `"1234" not in stored`
    flaky.
    """
    from werkzeug.security import check_password_hash

    create_player(db, "alice", "1234")
    create_player(db, "bob", "1234")
    alice, bob = _stored_hash(db, "alice"), _stored_hash(db, "bob")

    assert alice and bob
    assert alice != "1234" and bob != "1234"
    # Same code, different stored values: it is salted, not the code itself.
    assert alice != bob
    # werkzeug's format is "method[:params]$salt$digest".
    assert alice.count("$") == 2
    assert alice.split("$")[0].split(":")[0] in {"scrypt", "pbkdf2"}
    assert check_password_hash(alice, "1234")


def test_verify_code(db):
    alice = create_player(db, "alice", "1234")
    alice = db.execute("SELECT * FROM users WHERE id = ?", (alice["id"],)).fetchone()
    assert verify_user_code(dict(alice), "1234")
    assert not verify_user_code(dict(alice), "9999")


def test_verify_code_accepts_a_raw_row(db):
    """Callers hand us sqlite3.Row on SQLite and dict on Postgres."""
    alice = create_player(db, "alice", "1234")
    row = db.execute("SELECT * FROM users WHERE id = ?", (alice["id"],)).fetchone()
    assert verify_user_code(row, "1234")
    assert not verify_user_code(row, "9999")


@pytest.mark.parametrize("bad", ["123", "12345", "abcd", "12a4", "", "12 4"])
def test_non_four_digit_codes_rejected(db, bad):
    alice = create_player(db, "alice", "1234")
    with pytest.raises(ValueError):
        set_user_code(db, alice["id"], bad)


def test_set_user_code_rejects_none(db):
    alice = create_player(db, "alice", "1234")
    with pytest.raises(ValueError):
        set_user_code(db, alice["id"], None)


def test_create_player_rejects_duplicate_name(db):
    create_player(db, "alice", "1234")
    with pytest.raises(ValueError):
        create_player(db, "ALICE", "5678")


@pytest.mark.parametrize("bad", ["", "   ", "<script>", "x" * 25])
def test_create_player_rejects_bad_names(db, bad):
    with pytest.raises(ValueError):
        create_player(db, bad, "1234")


def test_create_player_with_a_bad_code_creates_no_roster_entry(db):
    """A rejected code must not leave a nameless-but-taken roster row behind."""
    with pytest.raises(ValueError):
        create_player(db, "alice", "12")
    assert db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 0
    # The name is still free, and the player is usable once created properly.
    create_player(db, "alice", "1234")
    assert authenticate(db, "alice", "1234")["username"] == "alice"


def test_create_player_stores_the_code_immediately(db):
    alice = create_player(db, "alice", "1234")
    row = db.execute(
        "SELECT pin_hash, failed_attempts, locked_until FROM users WHERE id = ?",
        (alice["id"],),
    ).fetchone()
    assert row["pin_hash"]
    assert row["failed_attempts"] == 0
    assert row["locked_until"] is None


def test_list_players(db):
    create_player(db, "bob", "1111")
    create_player(db, "alice", "2222")
    names = [p["username"] for p in list_players(db)]
    assert names == ["alice", "bob"]   # sorted case-insensitively
    assert all(p["locked"] is False for p in list_players(db))


def test_list_players_marks_locked_players(db):
    create_player(db, "alice", "1234")
    create_player(db, "bob", "5678")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    locked = {p["username"]: p["locked"] for p in list_players(db)}
    assert locked == {"alice": True, "bob": False}


# --- authentication ---

def test_authenticate_success(db):
    create_player(db, "alice", "1234")
    user = authenticate(db, "alice", "1234")
    assert user["username"] == "alice"


def test_authenticate_wrong_code_raises(db):
    create_player(db, "alice", "1234")
    with pytest.raises(ValueError):
        authenticate(db, "alice", "9999")


def test_authenticate_unknown_name_raises_and_creates_nothing(db):
    with pytest.raises(ValueError):
        authenticate(db, "nobody", "1234")
    count = db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    assert count == 0


def test_authenticate_is_case_insensitive(db):
    create_player(db, "Alice", "1234")
    assert authenticate(db, "  aLiCe ", "1234")["username"] == "Alice"


def test_player_without_a_code_cannot_sign_in(db):
    """Legacy rows migrated in with a NULL pin_hash are not a way in."""
    db.execute("INSERT INTO users (username) VALUES (?)", ("legacy",))
    db.commit()
    with pytest.raises(ValueError):
        authenticate(db, "legacy", "1234")


def test_lockout_after_max_failed_attempts(db):
    create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")

    # Even the correct code is refused while locked.
    with pytest.raises(ValueError, match="[Tt]oo many"):
        authenticate(db, "alice", "1234")


def test_successful_signin_resets_failed_attempts(db):
    create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    authenticate(db, "alice", "1234")
    row = db.execute("SELECT failed_attempts FROM users WHERE username = ?", ("alice",)).fetchone()
    assert row["failed_attempts"] == 0


def test_unlock_user(db):
    create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    assert unlock_user(db, "alice")
    assert authenticate(db, "alice", "1234")["username"] == "alice"
    assert not unlock_user(db, "nobody")


def test_setting_a_code_clears_the_lockout(db):
    alice = create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    set_user_code(db, alice["id"], "4321")
    assert authenticate(db, "alice", "4321")["username"] == "alice"


def test_expired_lockout_lets_the_player_back_in(db):
    create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    _set_locked_until(db, "alice", past)
    assert authenticate(db, "alice", "1234")["username"] == "alice"


def test_expired_lockout_restores_the_full_attempt_allowance(db):
    """Waiting out the lockout must reset the counter, not leave it at the cap.

    Otherwise the player comes back with failed_attempts still at the limit and
    a single typo re-locks them instantly, forever — which defeats the point of
    a short, forgiving lockout window.
    """
    create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    _set_locked_until(db, "alice", past)

    # The first wrong code after the window is attempt 1 of a fresh allowance.
    with pytest.raises(ValueError, match="don't match"):
        authenticate(db, "alice", "9999")
    row = db.execute(
        "SELECT failed_attempts, locked_until FROM users WHERE username = ?", ("alice",)
    ).fetchone()
    assert row["failed_attempts"] == 1
    assert row["locked_until"] is None

    # And the rest of the allowance is genuinely there: MAX-1 more misses, still open.
    for _ in range(MAX_FAILED_ATTEMPTS - 2):
        with pytest.raises(ValueError, match="don't match"):
            authenticate(db, "alice", "9999")
    assert authenticate(db, "alice", "1234")["username"] == "alice"


def test_malformed_locked_until_is_ignored(db):
    create_player(db, "alice", "1234")
    _set_locked_until(db, "alice", "not-a-timestamp")
    assert authenticate(db, "alice", "1234")["username"] == "alice"


def test_naive_locked_until_is_treated_as_utc(db):
    """A stored value without an offset must not blow up the comparison."""
    create_player(db, "alice", "1234")
    future = (datetime.now(timezone.utc) + timedelta(minutes=30)).replace(tzinfo=None)
    _set_locked_until(db, "alice", future.isoformat())
    with pytest.raises(ValueError, match="[Tt]oo many"):
        authenticate(db, "alice", "1234")


# --- migrations ---

@pytest.mark.skipif(bool(TEST_DATABASE_URL), reason="SQLite-specific migration path")
def test_migration_backfills_columns_for_existing_rows(tmp_path, monkeypatch):
    """Production databases already hold users with picks — the new columns
    must be added in place, with existing rows ending up at 0 / NULL."""
    path = tmp_path / "legacy.db"
    legacy = sqlite3.connect(str(path))
    legacy.execute(
        """CREATE TABLE users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            pin_hash TEXT
        )"""
    )
    legacy.execute("INSERT INTO users (username) VALUES ('oldtimer')")
    legacy.commit()
    legacy.close()

    monkeypatch.setattr(data, "DATABASE_URL", "")
    monkeypatch.setattr(data, "DB_PATH", path)
    init_db()

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT id, failed_attempts, locked_until, session_epoch "
            "FROM users WHERE username = 'oldtimer'"
        ).fetchone()
        assert row["failed_attempts"] == 0
        assert row["locked_until"] is None
        assert row["session_epoch"] == 0
        # And the surviving player can be given a code and sign in.
        set_user_code(conn, row["id"], "1234")
        assert authenticate(conn, "oldtimer", "1234")["username"] == "oldtimer"
    finally:
        conn.close()


# --- routes ---

@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _login(client, username, code):
    return client.post("/login", data={"username": username, "code": code})


def test_login_page_does_not_list_the_roster(client, db):
    """The page is public: anyone with the URL must not learn who plays."""
    create_player(db, "alice", "1234")
    resp = client.get("/login")
    assert resp.status_code == 200
    assert b"alice" not in resp.data
    assert b'name="username"' in resp.data, "a name field to type into instead"


def test_login_page_has_no_invite_code_field(client, db):
    resp = client.get("/login")
    assert b"invite_code" not in resp.data


def test_correct_code_signs_in(client, db):
    create_player(db, "alice", "1234")
    resp = _login(client, "alice", "1234")
    assert resp.status_code == 302
    with client.session_transaction() as sess:
        assert "user_id" in sess


def test_wrong_code_rejected(client, db):
    create_player(db, "alice", "1234")
    resp = _login(client, "alice", "9999")
    assert resp.status_code == 200
    with client.session_transaction() as sess:
        assert "user_id" not in sess


def test_unknown_name_does_not_create_account(client, db):
    resp = _login(client, "mallory", "1234")
    assert resp.status_code == 200
    assert db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 0


def test_admin_can_add_player(client, db):
    create_player(db, "alice", "1234")
    _login(client, "alice", "1234")
    resp = client.post("/players/add", data={"username": "bob", "code": "5678"})
    assert resp.status_code == 302
    assert authenticate(db, "bob", "5678")["username"] == "bob"


def test_admin_can_reset_a_code(client, db):
    create_player(db, "alice", "1234")
    create_player(db, "bob", "5678")
    _login(client, "alice", "1234")
    resp = client.post("/players/set-code", data={"username": "bob", "code": "4321"})
    assert resp.status_code == 302
    assert authenticate(db, "bob", "4321")["username"] == "bob"


def test_admin_can_unlock_a_player(client, db):
    create_player(db, "alice", "1234")
    create_player(db, "bob", "5678")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "bob", "0000")
    _login(client, "alice", "1234")
    resp = client.post("/players/unlock", data={"username": "bob"})
    assert resp.status_code == 302
    assert authenticate(db, "bob", "5678")["username"] == "bob"


def test_anonymous_request_redirects_to_login(client, db):
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]


# --- roster bootstrap CLI ---

def test_roster_cli_creates_player(db, capsys):
    from elogim.roster import main

    assert main(["alice", "1234"]) == 0
    assert authenticate(db, "alice", "1234")["username"] == "alice"


def test_roster_cli_resets_existing_player(db):
    from elogim.roster import main

    create_player(db, "alice", "1234")
    assert main(["alice", "4321"]) == 0
    assert authenticate(db, "alice", "4321")["username"] == "alice"


def test_roster_cli_rejects_bad_code(db):
    from elogim.roster import main

    assert main(["alice", "12"]) == 1


@pytest.mark.skipif(bool(TEST_DATABASE_URL), reason="names the SQLite target")
def test_roster_cli_says_when_it_wrote_to_sqlite(db, capsys):
    from elogim.roster import main

    assert main(["alice", "1234"]) == 0
    assert "local SQLite" in capsys.readouterr().out


def test_apply_dotenv_fills_unset_database_url(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    env = tmp_path / ".env"
    env.write_text('DATABASE_URL="postgresql://example/elogim"\n')

    from elogim.roster import _apply_dotenv

    _apply_dotenv(env)
    assert os.environ["DATABASE_URL"] == "postgresql://example/elogim"
    del os.environ["DATABASE_URL"]


def test_apply_dotenv_does_not_override_a_real_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://already-set/db")
    env = tmp_path / ".env"
    env.write_text('DATABASE_URL="postgresql://from-file/db"\n')

    from elogim.roster import _apply_dotenv

    _apply_dotenv(env)
    assert os.environ["DATABASE_URL"] == "postgresql://already-set/db"
