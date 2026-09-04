"""Non-admin 403 coverage for the /players/* admin routes.

Isolated in its own file because ELOGIM_ADMIN_USERS is only read once, at
`elogim.app` import time. Getting a *non-empty* admin allowlist into that
module (so a signed-in user can genuinely be "not admin") means forcing a
fresh import with the env var set — which, if done in a shared test file,
would leave a differently-configured `elogim.app` cached in sys.modules for
every test that imports it afterwards (e.g. tests/test_auth.py, where the
admin tests rely on the default "empty allowlist = everyone is admin").
The fixtures below force a fresh import for this file's tests only, and
evict the module again afterwards so later imports get the default config.
"""

import os
import sys

import pytest

import elogim.data as data
from elogim.data import (
    MAX_FAILED_ATTEMPTS,
    authenticate,
    create_player,
    get_db,
    init_db,
)

ADMIN_NAME = "adminuser"
NONADMIN_NAME = "regular"


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "DATABASE_URL", "")
    monkeypatch.setattr(data, "DB_PATH", tmp_path / "test.db")
    init_db()
    conn = get_db()
    yield conn
    conn.close()


@pytest.fixture
def client(db, monkeypatch):
    """A test client for a freshly-imported elogim.app with a non-empty
    ELOGIM_ADMIN_USERS, so a signed-in user can be genuinely non-admin."""
    monkeypatch.setenv("ELOGIM_ADMIN_USERS", ADMIN_NAME)
    sys.modules.pop("elogim.app", None)
    import elogim.app as app_module

    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c
    # Evict so the next test file's import picks up the real (unset) env var.
    sys.modules.pop("elogim.app", None)


def _login(client, username, code):
    return client.post("/login", data={"username": username, "code": code})


def test_players_add_forbidden_for_non_admin(client, db):
    create_player(db, NONADMIN_NAME, "1111")
    _login(client, NONADMIN_NAME, "1111")

    resp = client.post("/players/add", data={"username": "newperson", "code": "2222"})

    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Admin only"}
    count = db.execute(
        "SELECT COUNT(*) AS c FROM users WHERE LOWER(username) = LOWER(?)", ("newperson",)
    ).fetchone()["c"]
    assert count == 0


def test_players_set_code_forbidden_for_non_admin(client, db):
    create_player(db, NONADMIN_NAME, "1111")
    create_player(db, "bob", "5678")
    _login(client, NONADMIN_NAME, "1111")

    resp = client.post("/players/set-code", data={"username": "bob", "code": "9999"})

    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Admin only"}
    # The code was not changed: the old one still works, the "new" one doesn't.
    assert authenticate(db, "bob", "5678")["username"] == "bob"
    with pytest.raises(ValueError):
        authenticate(db, "bob", "9999")


def test_players_unlock_forbidden_for_non_admin(client, db):
    create_player(db, NONADMIN_NAME, "1111")
    create_player(db, "bob", "5678")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "bob", "0000")
    _login(client, NONADMIN_NAME, "1111")

    resp = client.post("/players/unlock", data={"username": "bob"})

    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Admin only"}
    # Still locked: even the correct code is refused.
    with pytest.raises(ValueError, match="[Tt]oo many"):
        authenticate(db, "bob", "5678")
