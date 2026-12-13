"""Getting from one week's slate to the next.

The page carried one control for this: an admin-only "Advance to Next Week"
button that POSTed /advance. It did not do what it said. /advance moves the
stored ESPN pointer, not the page, so for any week still being played it
refused with a 400 whose JSON body a form POST renders as a blank page — and
on the rare week where it succeeded, the next sync set the pointer straight
back to whatever week ESPN was naming.

What it was reached for is navigation, so that is what the slate carries now:
prev/next links, for every player, pointing only at weeks that have games.
"""

import os
import re
from datetime import datetime, timedelta, timezone

import pytest

import elogim.data as data
from elogim.data import add_game, get_db, get_or_create_user, init_db, set_setting

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]

SEASON = 2026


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
    """Weeks 1-3 on the board, ESPN pointing at week 2. The kickoffs are in
    the future so nothing is locked; /sync is stubbed out because the landing
    page tries one when the scoreboard is stale."""
    from elogim.app import app

    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (SEASON, 2, 2)
    )
    monkeypatch.setattr("elogim.espn.fetch_week", lambda *a, **k: [])

    app.config["TESTING"] = True
    kickoff = datetime.now(timezone.utc) + timedelta(days=3)
    for week, (home, away) in enumerate([("KC", "BAL"), ("WAS", "TB"), ("GB", "CHI")], 1):
        gid = add_game(db, SEASON, week, home, away)
        db.execute(
            "UPDATE games SET kickoff = ? WHERE id = ?",
            (kickoff.isoformat().replace("+00:00", "Z"), gid),
        )
    set_setting(db, "current_season", str(SEASON))
    set_setting(db, "current_week", "2")
    db.commit()

    alice = get_or_create_user(db, "alice")
    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        yield c


def _links(body: str) -> dict[str, str]:
    """The rel -> href of the prev/next links at the foot of the slate."""
    block = re.search(r'<nav class="week-jump".*?</nav>', body, re.S)
    if block is None:
        return {}
    return dict(re.findall(r'rel="(prev|next)" href="([^"]+)"', block.group(0)))


def test_the_slate_links_to_the_week_either_side_of_it(client):
    links = _links(client.get("/week/2").data.decode())
    assert links == {"prev": "/week/1", "next": "/week/3"}


def test_the_link_lands_on_a_slate_that_renders(client):
    """The point of the whole exercise: clicking through gets you the next
    week's games, not a JSON error page."""
    body = client.get("/week/2").data.decode()
    resp = client.get(_links(body)["next"])
    assert resp.status_code == 200
    assert "Week 3 Matchups" in resp.data.decode()
    assert "CHI" in resp.data.decode()


def test_the_first_and_last_weeks_have_nowhere_to_go_back_or_on_to(client):
    assert "prev" not in _links(client.get("/week/1").data.decode())
    assert "next" in _links(client.get("/week/1").data.decode())
    assert "next" not in _links(client.get("/week/3").data.decode())
    assert "prev" in _links(client.get("/week/3").data.decode())


def test_a_week_that_has_not_been_synced_is_never_linked_to(client, db):
    """Only weeks with games are offered. A link to an empty week is a dead
    end — and with two weeks pulled ahead on every sync, the next slate is
    normally already here."""
    assert _links(client.get("/week/3").data.decode()).get("next") is None

    add_game(db, SEASON, 4, "SF", "SEA")
    db.commit()
    assert _links(client.get("/week/3").data.decode())["next"] == "/week/4"


def test_going_back_from_week_one_never_lands_in_the_preseason(client, db):
    """August slates are not part of the league, and the week nav does not
    show them. Neither does this."""
    add_game(db, SEASON, -1, "KC", "DET")
    db.commit()
    assert "prev" not in _links(client.get("/week/1").data.decode())


def test_every_player_can_reach_next_week_not_only_an_admin(client, db, monkeypatch):
    """The old button was admin-gated, so a player who wanted to pick early
    had to ask. Looking at a week is not an admin act."""
    import elogim.app as app_module

    monkeypatch.setattr(app_module, "OPEN_ADMIN", False)
    monkeypatch.setattr(app_module, "ADMIN_USERS", {"someone-else"})

    body = client.get("/week/2").data.decode()
    assert "Add Game" not in body, "fixture is still an admin — the gate did not apply"
    assert _links(body) == {"prev": "/week/1", "next": "/week/3"}


def test_the_button_that_did_not_work_is_gone(client):
    """/advance is still there as an escape hatch for a season played without
    ESPN, but nothing on the page POSTs to it: a control that answers a raw
    400 for every week still being played is worse than no control."""
    body = client.get("/week/2").data.decode()
    assert "Advance to Next Week" not in body
    assert 'action="/advance"' not in body


def test_an_unsynced_week_still_offers_the_way_back(client):
    """/week/<n> is reachable by hand and by a stale bookmark. Landing on a
    week with nothing on it should not be a dead end."""
    assert _links(client.get("/week/9").data.decode()) == {"prev": "/week/3"}


def test_a_preseason_page_points_forward_into_the_season(client, db):
    """A past season opens on the first week it holds, which can be an August
    one. Preseason weeks are off the nav, so the link is the way out of it."""
    add_game(db, SEASON - 1, -1, "KC", "DET")
    add_game(db, SEASON - 1, 5, "KC", "DET")
    db.commit()

    body = client.get("/season/%d" % (SEASON - 1)).data.decode()
    assert "Preseason Week 3" in body, "the fixture did not land on a preseason week"
    assert _links(body) == {"next": "/season/%d/week/5" % (SEASON - 1)}


def test_a_past_season_links_to_its_own_weeks(client, db):
    """Week links used to be /week/<n>, which always renders the *current*
    season, so a past season could not be browsed past its first slate."""
    for week, (home, away) in enumerate([("DAL", "NYG"), ("PHI", "SF")], 1):
        add_game(db, SEASON - 1, week, home, away)
    db.commit()

    body = client.get(f"/season/{SEASON - 1}").get_data(as_text=True)
    assert f'href="/season/{SEASON - 1}/week/2"' in body
    assert 'href="/week/2"' not in body

    week2 = client.get(f"/season/{SEASON - 1}/week/2").get_data(as_text=True)
    assert f'href="/season/{SEASON - 1}/week/2" class="active"' in week2


def test_the_current_season_keeps_short_week_links(client):
    body = client.get("/week/2").get_data(as_text=True)
    assert 'href="/week/3"' in body
