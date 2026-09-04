"""Non-admin 403 coverage for remaining admin routes.

Isolated in its own file because ELOGIM_ADMIN_USERS is only read once, at
`elogim.app` import time. Getting a *non-empty* admin allowlist into that
module (so a signed-in user can genuinely be "not admin") means forcing a
fresh import with the env var set — which, if done in a shared test file,
would leave a differently-configured `elogim.app` cached in sys.modules for
every test that imports it afterwards.
"""

import sys

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, init_db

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
    monkeypatch.setenv("ELOGIM_ADMIN_USERS", ADMIN_NAME)
    sys.modules.pop("elogim.app", None)
    import elogim.app as app_module

    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as c:
        yield c
    sys.modules.pop("elogim.app", None)


def _sign_in(client, db, name):
    user = create_player(db, name, f"{name}@example.test")
    with client.session_transaction() as sess:
        sess["user_id"] = user["id"]
        sess["epoch"] = 0
    return user


def test_advance_forbidden_for_non_admin(client, db):
    _sign_in(client, db, NONADMIN_NAME)
    resp = client.post("/advance")
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Admin only"}


def test_add_game_forbidden_for_non_admin(client, db):
    _sign_in(client, db, NONADMIN_NAME)
    resp = client.post("/add-game", data={"home_team": "KC", "away_team": "BAL", "week": "1"})
    assert resp.status_code == 403
    assert resp.get_json() == {"error": "Admin only"}
