"""Brute-force resistance for 4-digit sign-in codes.

Two layers: each lockout in a row lasts twice as long as the last (capped at
a day), so one name cannot be walked through 10,000 codes; and one address
gets a fixed number of wrong codes an hour across all names, so the roster
cannot be sprayed either.
"""

import os
from datetime import datetime, timedelta, timezone

import pytest

import elogim.data as data
from elogim import ratelimit
from elogim.data import (
    LOCKOUT_MAX_MINUTES,
    LOCKOUT_MINUTES,
    MAX_FAILED_ATTEMPTS,
    authenticate,
    create_player,
    get_db,
    init_db,
    lockout_minutes,
    set_user_code,
    unlock_user,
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


def _row(db, name):
    return db.execute(
        "SELECT failed_attempts, locked_until, lockouts FROM users WHERE username = ?", (name,)
    ).fetchone()


def _lock_out(db, name):
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, name, "9999")


def _expire_lock(db, name):
    past = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    db.execute("UPDATE users SET locked_until = ? WHERE username = ?", (past, name))
    db.commit()


def _minutes_left(db, name):
    until = datetime.fromisoformat(_row(db, name)["locked_until"])
    return (until - datetime.now(timezone.utc)).total_seconds() / 60


def test_lockouts_double_and_cap_at_a_day():
    assert lockout_minutes(1) == LOCKOUT_MINUTES
    assert lockout_minutes(2) == 2 * LOCKOUT_MINUTES
    assert lockout_minutes(3) == 4 * LOCKOUT_MINUTES
    assert lockout_minutes(50) == LOCKOUT_MAX_MINUTES == 24 * 60


def test_a_second_lockout_in_a_row_lasts_twice_as_long(db):
    create_player(db, "alice", "1234")
    _lock_out(db, "alice")
    assert _row(db, "alice")["lockouts"] == 1
    assert LOCKOUT_MINUTES - 1 < _minutes_left(db, "alice") <= LOCKOUT_MINUTES

    # The window passes; the guesser carries on and is locked again.
    _expire_lock(db, "alice")
    _lock_out(db, "alice")
    assert _row(db, "alice")["lockouts"] == 2
    assert 2 * LOCKOUT_MINUTES - 1 < _minutes_left(db, "alice") <= 2 * LOCKOUT_MINUTES


def test_the_locked_message_gives_the_real_wait(db):
    create_player(db, "alice", "1234")
    db.execute("UPDATE users SET lockouts = 6 WHERE username = 'alice'")
    db.commit()
    _lock_out(db, "alice")  # 7th lockout: 15 * 64 min = 16 h
    with pytest.raises(ValueError, match="16 hours"):
        authenticate(db, "alice", "1234")


def test_a_correct_code_clears_the_streak(db):
    create_player(db, "alice", "1234")
    _lock_out(db, "alice")
    _expire_lock(db, "alice")
    authenticate(db, "alice", "1234")
    assert _row(db, "alice")["lockouts"] == 0


@pytest.mark.parametrize("clear", ["unlock", "reset_code"])
def test_admin_unlock_or_code_reset_clears_the_streak(db, clear):
    user = create_player(db, "alice", "1234")
    _lock_out(db, "alice")
    if clear == "unlock":
        assert unlock_user(db, "alice")
    else:
        set_user_code(db, user["id"], "4321")
    assert _row(db, "alice")["lockouts"] == 0
    assert _row(db, "alice")["locked_until"] is None


# --- per-IP limit ---

def test_an_address_is_blocked_after_too_many_failures():
    for i in range(ratelimit.MAX_FAILURES - 1):
        ratelimit.record_failure("1.2.3.4", now=100.0 + i)
    assert not ratelimit.is_blocked("1.2.3.4", now=200.0)
    ratelimit.record_failure("1.2.3.4", now=200.0)
    assert ratelimit.is_blocked("1.2.3.4", now=201.0)
    assert not ratelimit.is_blocked("5.6.7.8", now=201.0)


def test_the_block_lifts_as_failures_age_out():
    for _ in range(ratelimit.MAX_FAILURES):
        ratelimit.record_failure("1.2.3.4", now=0.0)
    assert ratelimit.is_blocked("1.2.3.4", now=ratelimit.WINDOW_SECONDS - 1)
    assert not ratelimit.is_blocked("1.2.3.4", now=ratelimit.WINDOW_SECONDS)


@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _login(client, name, code, ip="203.0.113.7"):
    return client.post(
        "/login", data={"username": name, "code": code}, environ_base={"REMOTE_ADDR": ip}
    )


def test_spraying_the_roster_from_one_address_gets_blocked(client, db):
    names = [f"p{i}" for i in range(5)]
    for n in names:
        create_player(db, n, "1234")
    # Spread across names so no single account reaches its own lockout.
    for i in range(ratelimit.MAX_FAILURES):
        _login(client, names[i % len(names)], "9999")

    resp = _login(client, "p0", "1234")
    assert b"from this network" in resp.data
    with client.session_transaction() as s:
        assert "user_id" not in s

    # Another address is unaffected.
    resp = _login(client, "p0", "1234", ip="198.51.100.1")
    assert resp.status_code == 302


def test_blocked_attempts_do_not_keep_adding_to_the_record(client, db):
    create_player(db, "alice", "1234")
    for _ in range(ratelimit.MAX_FAILURES + 30):
        _login(client, "nobody", "9999")
    assert len(ratelimit._failures["203.0.113.7"]) == ratelimit.MAX_FAILURES


# --- reading the client address ---

@pytest.fixture
def deployed(monkeypatch):
    """Behave like a real deploy: no local leniency on private addresses."""
    import elogim.app as app_module

    monkeypatch.setattr(app_module, "IS_LOCAL", False)
    monkeypatch.setattr(app_module, "_warned_ip_detection", False)
    return app_module


def _ip_for(app_module, headers=None, remote="10.1.2.3"):
    with app_module.app.test_request_context(
        "/login", headers=headers or {}, environ_base={"REMOTE_ADDR": remote}
    ):
        return app_module._client_ip()


def test_on_render_the_cloudflare_header_names_the_player(deployed, monkeypatch):
    monkeypatch.setattr(deployed, "CLIENT_IP_HEADER", "CF-Connecting-IP")
    ip = _ip_for(
        deployed,
        headers={
            "CF-Connecting-IP": "81.107.0.110",
            # As Render delivers it: a client-sent value first, then real hops.
            "X-Forwarded-For": "192.0.2.44, 81.107.0.110, 172.71.0.9, 10.0.0.5",
        },
    )
    assert ip == "81.107.0.110"


def test_an_internal_address_turns_the_ip_limit_off_not_on_everyone(
    deployed, monkeypatch, caplog
):
    """If detection is wrong, every player arrives as the same proxy address.
    Treating that as one client would let one guesser block the family, so
    the per-IP limit stands down and says so once."""
    monkeypatch.setattr(deployed, "CLIENT_IP_HEADER", "")
    with caplog.at_level("WARNING"):
        assert _ip_for(deployed, remote="10.0.0.5") is None
        assert _ip_for(deployed, remote="10.0.0.6") is None
    assert sum("per-IP limit" in r.message for r in caplog.records) == 1


def test_a_missing_or_garbage_header_is_unknown(deployed, monkeypatch):
    monkeypatch.setattr(deployed, "CLIENT_IP_HEADER", "CF-Connecting-IP")
    assert _ip_for(deployed) is None
    assert _ip_for(deployed, headers={"CF-Connecting-IP": "not-an-ip"}) is None


def test_an_unknown_address_is_never_blocked_or_recorded():
    for _ in range(ratelimit.MAX_FAILURES * 2):
        ratelimit.record_failure(None)
    assert not ratelimit.is_blocked(None)
    assert not ratelimit._failures


def test_with_detection_broken_the_per_player_lockout_still_holds(
    deployed, client, db, monkeypatch
):
    monkeypatch.setattr(deployed, "CLIENT_IP_HEADER", "")
    create_player(db, "alice", "1234")
    for _ in range(ratelimit.MAX_FAILURES + 5):
        _login(client, "alice", "9999", ip="10.0.0.5")
    assert not ratelimit._failures
    resp = _login(client, "alice", "1234", ip="10.0.0.5")
    assert b"Too many wrong codes. Try again" in resp.data


# --- a stranger cannot lock a player out of their own phone ---

def _lock_out_over_http(client, name):
    from elogim.data import MAX_FAILED_ATTEMPTS

    for i in range(MAX_FAILED_ATTEMPTS):
        # A fresh address each time, so the per-IP limit is not what stops it.
        _login(client, name, "9999", ip=f"198.51.100.{i + 10}")


def test_a_player_signs_in_from_their_own_device_through_a_strangers_lockout(client, db):
    create_player(db, "alice", "1234")
    assert _login(client, "alice", "1234").status_code == 302  # this phone, once
    client.post("/logout")

    with client.application.test_client() as stranger:
        _lock_out_over_http(stranger, "alice")
        locked = _login(stranger, "alice", "1234")
        assert b"Too many wrong codes. Try again" in locked.data, "strangers still stopped"

    resp = _login(client, "alice", "1234")
    assert resp.status_code == 302, "the owner's phone is not shut out"
    row = db.execute("SELECT locked_until FROM users WHERE username = 'alice'").fetchone()
    assert row["locked_until"] is None, "and signing in clears the stranger's lock"


def test_a_device_cookie_for_one_player_does_not_exempt_another(client, db):
    create_player(db, "alice", "1234")
    create_player(db, "bob", "5678")
    _login(client, "alice", "1234")
    client.post("/logout")
    _lock_out_over_http(client, "bob")

    resp = _login(client, "bob", "5678", ip="192.0.2.50")
    assert b"Too many wrong codes. Try again" in resp.data


def test_wrong_codes_from_the_owners_device_do_not_lock_the_account(client, db):
    from elogim.data import MAX_FAILED_ATTEMPTS

    create_player(db, "alice", "1234")
    _login(client, "alice", "1234")
    client.post("/logout")
    for i in range(MAX_FAILED_ATTEMPTS):
        _login(client, "alice", "9999", ip=f"198.51.100.{i + 10}")
    row = db.execute("SELECT locked_until FROM users WHERE username = 'alice'").fetchone()
    assert row["locked_until"] is None


def _guess_past_the_lockout(client, name):
    """Wrong codes from fresh addresses; the reply to the right one after them."""
    _lock_out_over_http(client, name)
    return _login(client, name, "5678", ip="192.0.2.50")


def test_a_code_reset_ends_a_devices_lockout_exemption(client, db):
    """A browser cut off by a reset must not go on guessing the new code
    without a lockout just because it signed in once."""
    alice = create_player(db, "alice", "1234")
    _login(client, "alice", "1234")
    set_user_code(db, alice["id"], "5678")

    assert b"Too many wrong codes. Try again" in _guess_past_the_lockout(client, "alice").data
    assert b"Hi, alice" in client.get("/login").data, "still greeted, just not exempt"


def test_a_device_cookie_from_before_epochs_is_greeted_but_not_exempt(deployed, client, db):
    alice = create_player(db, "alice", "5678")
    client.set_cookie(deployed.DEVICE_COOKIE, deployed._device_signer.dumps(alice["id"]))
    assert b"Hi, alice" in client.get("/login").data

    assert b"Too many wrong codes. Try again" in _guess_past_the_lockout(client, "alice").data


def test_changing_your_own_code_keeps_this_device_exempt(client, db):
    create_player(db, "alice", "1234")
    _login(client, "alice", "1234")
    client.post("/account/code", data={"current_code": "1234", "new_code": "5678"})
    client.post("/logout")

    assert _guess_past_the_lockout(client, "alice").status_code == 302


def test_unknown_name_costs_the_same_hash_check_as_a_known_one(db, monkeypatch):
    """A wrong code for a real player runs a slow password hash (~100 ms);
    an unknown name used to return at once (~1 ms), so timing alone said
    which names are on the roster. Both paths must hash exactly once."""
    import werkzeug.security

    from elogim import data

    data.create_player(db, "Riley", "4821")
    calls = []
    real = werkzeug.security.check_password_hash
    monkeypatch.setattr(
        werkzeug.security, "check_password_hash", lambda h, c: calls.append(h) or real(h, c)
    )

    for name in ("Riley", "Nobody"):
        calls.clear()
        with pytest.raises(ValueError) as err:
            data.authenticate(db, name, "0000")
        assert str(err.value) == data.BAD_SIGNIN
        assert len(calls) == 1, name
