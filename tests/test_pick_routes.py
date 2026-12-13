"""The two pick endpoints, including the one nothing on the page calls.

`/api/pick` is what the slider posts to. `/pick` is a form-shaped sibling --
no template references it, and it predates the AJAX save. It is left in place
as the no-JavaScript shape of the same action, but an unreferenced route is
one nobody notices breaking, so both are pinned here.

Both used to answer 500 to a request that was merely incomplete: `/pick` on a
non-numeric game_id, `/api/pick` on a body missing home_prob. Neither is
reachable from the page, but "the server broke" and "you sent me half a
request" are different things to find in a log at 1am on a Sunday.
"""

import os
from datetime import datetime, timedelta, timezone

import pytest

import elogim.data as data
from elogim.data import add_game, create_player, get_db, init_db, set_setting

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
def game(db):
    season = datetime.now(timezone.utc).year
    gid = add_game(db, season, 1, "KC", "BAL")
    db.execute(
        "UPDATE games SET kickoff = ? WHERE id = ?",
        ((datetime.now(timezone.utc) + timedelta(days=2)).isoformat(), gid),
    )
    set_setting(db, "current_season", str(season))
    set_setting(db, "current_week", "1")
    db.commit()
    return gid


@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    create_player(db, "alice", "1111")
    with app.test_client() as c:
        c.post("/login", data={"username": "alice", "code": "1111"})
        yield c


def _stored(db, game_id):
    return db.execute(
        "SELECT home_prob FROM picks WHERE game_id = ?", (game_id,)
    ).fetchone()


def test_the_form_route_stores_a_pick_and_sends_you_back(client, db, game):
    resp = client.post("/pick", data={"game_id": game, "home_prob": "0.7"})

    assert resp.status_code == 302
    assert _stored(db, game)["home_prob"] == pytest.approx(0.7)


def test_the_api_route_stores_a_pick_and_says_so(client, db, game):
    resp = client.post("/api/pick", json={"game_id": game, "home_prob": 0.7})

    assert resp.status_code == 200
    assert resp.get_json() == {"ok": True}
    assert _stored(db, game)["home_prob"] == pytest.approx(0.7)


@pytest.mark.parametrize(
    "payload",
    [
        {"game_id": "abc", "home_prob": "0.7"},   # not a number
        {"game_id": "1"},                          # no probability
        {"home_prob": "0.7"},                      # no game
        {},                                        # nothing at all
    ],
)
def test_the_form_route_answers_400_to_a_malformed_post(client, game, payload):
    resp = client.post("/pick", data=payload)

    assert resp.status_code == 400, "an incomplete request is not a server error"
    assert "required" in resp.get_json()["error"]


@pytest.mark.parametrize(
    "payload",
    [
        {"game_id": 1},                        # no probability
        {"home_prob": 0.7},                    # no game
        {"game_id": 1, "home_prob": "lots"},   # not a number
        {"game_id": None, "home_prob": None},  # nulls
    ],
)
def test_the_api_route_answers_400_to_a_malformed_body(client, game, payload):
    resp = client.post("/api/pick", json=payload)

    assert resp.status_code == 400
    assert "required" in resp.get_json()["error"]


def test_a_body_that_is_not_json_at_all_is_still_a_415(client, game):
    """Flask's own answer, and the right one -- worth pinning so the guard
    above is never widened into swallowing it."""
    resp = client.post("/api/pick", data="game_id=1", content_type="text/plain")

    assert resp.status_code == 415


@pytest.mark.parametrize("route,send", [("/pick", "form"), ("/api/pick", "json")])
def test_neither_route_takes_a_pick_on_a_locked_game(client, db, route, send):
    season = datetime.now(timezone.utc).year
    gid = add_game(db, season, 1, "SF", "SEA")
    db.execute(
        "UPDATE games SET kickoff = ? WHERE id = ?",
        ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), gid),
    )
    db.commit()

    if send == "form":
        resp = client.post(route, data={"game_id": gid, "home_prob": "0.9"})
    else:
        resp = client.post(route, json={"game_id": gid, "home_prob": 0.9})

    assert resp.status_code == 400
    assert "locked" in resp.get_json()["error"].lower()
    assert _stored(db, gid) is None


@pytest.mark.parametrize("route", ["/pick", "/api/pick"])
def test_neither_route_takes_a_pick_from_a_stranger(db, game, route):
    """Both sit behind before_request. The API shape answers 401; the form
    shape redirects to the sign-in page."""
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as anonymous:
        resp = anonymous.post(route, json={"game_id": game, "home_prob": 0.9})

    assert resp.status_code in (302, 401)
    assert _stored(db, game) is None


def test_a_second_pick_replaces_the_first_rather_than_adding_one(client, db, game):
    """Changing your mind before kickoff is the normal case, and the slider
    sends one of these per drag."""
    client.post("/api/pick", json={"game_id": game, "home_prob": 0.7})
    client.post("/api/pick", json={"game_id": game, "home_prob": 0.2})

    rows = db.execute("SELECT home_prob FROM picks WHERE game_id = ?", (game,)).fetchall()
    assert len(rows) == 1
    assert rows[0]["home_prob"] == pytest.approx(0.2)


# -- Ordering. The page tags every edit with its own id and a counter, so a
# delayed save or a retry that reaches the server after a newer edit from the
# same page is dropped rather than putting the old value back.

def _tagged(client, game, home_prob, seq, page="page-a"):
    return client.post(
        "/api/pick",
        json={"game_id": game, "home_prob": home_prob, "client": page, "seq": seq},
    )


def test_an_older_edit_from_the_same_page_cannot_overwrite_a_newer_one(client, db, game):
    assert _tagged(client, game, 0.8, 2).get_json() == {"ok": True}

    late = _tagged(client, game, 0.6, 1)

    assert late.status_code == 200
    assert late.get_json() == {"ok": True, "stale": True}
    assert _stored(db, game)["home_prob"] == pytest.approx(0.8)


def test_a_retry_of_the_stored_edit_is_a_quiet_success(client, db, game):
    """The first copy got through but its answer was lost on the way back."""
    _tagged(client, game, 0.8, 3)

    again = _tagged(client, game, 0.8, 3)

    assert again.status_code == 200
    assert _stored(db, game)["home_prob"] == pytest.approx(0.8)


def test_newer_edits_from_the_same_page_still_save(client, db, game):
    _tagged(client, game, 0.6, 1)
    assert _tagged(client, game, 0.8, 2).get_json() == {"ok": True}
    assert _stored(db, game)["home_prob"] == pytest.approx(0.8)


@pytest.mark.parametrize("tagged", [True, False])
def test_another_page_or_an_untagged_save_always_wins(client, db, game, tagged):
    """Counters only order one page's own edits. A second tab, another
    device, or a request with no tag at all is last-write-wins, as before."""
    _tagged(client, game, 0.8, 50)

    if tagged:
        resp = _tagged(client, game, 0.3, 1, page="page-b")
    else:
        resp = client.post("/api/pick", json={"game_id": game, "home_prob": 0.3})

    assert resp.get_json() == {"ok": True}
    assert _stored(db, game)["home_prob"] == pytest.approx(0.3)


@pytest.mark.parametrize(
    "extra",
    [
        {"client": "page-a"},                   # no counter
        {"seq": 1},                             # no page
        {"client": "page-a", "seq": "1"},       # counter not a number
        {"client": "page-a", "seq": -1},
        {"client": "", "seq": 1},
        {"client": "x" * 65, "seq": 1},
    ],
)
def test_a_half_or_malformed_tag_is_a_400(client, db, game, extra):
    resp = client.post("/api/pick", json={"game_id": game, "home_prob": 0.7, **extra})

    assert resp.status_code == 400
    assert _stored(db, game) is None
