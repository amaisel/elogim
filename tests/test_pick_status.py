"""Who has picked this week.

The standings pane carries a "Who's in" list for the games still open, and
/picks/status answers the same question as JSON for a reminder running
outside the app. Counts only -- before kickoff a pick is private.
"""

import os
from datetime import datetime, timedelta, timezone

import pytest

import elogim.data as data
from elogim.data import (
    add_game,
    create_player,
    get_db,
    get_or_create_user,
    get_pick_status,
    init_db,
    make_pick,
    set_setting,
)

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]

SEASON = 2026
WEEK = 4
TOKEN = "pick-status-token"


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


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
def week(db):
    """One game already kicked off, two still open. Three players with codes
    and one legacy row that has none."""
    now = datetime.now(timezone.utc)
    started = add_game(db, SEASON, WEEK, "KC", "BAL")
    soon = add_game(db, SEASON, WEEK, "WAS", "TB")
    later = add_game(db, SEASON, WEEK, "GB", "CHI")
    for gid, ko in ((started, now - timedelta(hours=1)),
                    (soon, now + timedelta(days=1)),
                    (later, now + timedelta(days=2))):
        db.execute("UPDATE games SET kickoff = ? WHERE id = ?", (_iso(ko), gid))
    set_setting(db, "current_season", str(SEASON))
    set_setting(db, "current_week", str(WEEK))
    db.commit()

    alice = create_player(db, "alice", "1111")
    bob = create_player(db, "bob", "2222")
    create_player(db, "cara", "3333")
    get_or_create_user(db, "legacy")

    # Picks are made before kickoff, so write the started game's directly.
    db.execute(
        "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
        (bob["id"], started, "KC", 0.6),
    )
    make_pick(db, alice["id"], soon, 0.7)
    make_pick(db, alice["id"], later, 0.4)
    make_pick(db, bob["id"], later, 0.5)
    db.commit()
    return {"alice": alice, "bob": bob, "soon": soon, "later": later}


def test_counts_only_the_games_still_open(db, week):
    status = get_pick_status(db, SEASON, WEEK)
    assert status["open_games"] == 2
    by_name = {p["username"]: p for p in status["players"]}
    # bob's pick on the game that already started does not count toward
    # what is left to do.
    assert (by_name["alice"]["picked"], by_name["alice"]["missing"]) == (2, 0)
    assert (by_name["bob"]["picked"], by_name["bob"]["missing"]) == (1, 1)
    assert (by_name["cara"]["picked"], by_name["cara"]["missing"]) == (0, 2)
    assert status["done"] == 1


def test_furthest_behind_comes_first_and_legacy_rows_are_left_out(db, week):
    names = [p["username"] for p in get_pick_status(db, SEASON, WEEK)["players"]]
    assert names == ["cara", "bob", "alice"]


def test_next_deadline_is_the_first_game_that_player_still_owes(db, week):
    by_name = {p["username"]: p for p in get_pick_status(db, SEASON, WEEK)["players"]}
    soon_ko = db.execute("SELECT kickoff FROM games WHERE id = ?", (week["soon"],)).fetchone()["kickoff"]
    assert by_name["bob"]["next_deadline"] == soon_ko
    assert by_name["cara"]["next_deadline"] == soon_ko
    assert by_name["alice"]["next_deadline"] is None


def test_a_week_with_nothing_open_owes_nothing(db, week):
    status = get_pick_status(db, SEASON, WEEK + 1)
    assert status["open_games"] == 0
    assert all(p["missing"] == 0 for p in status["players"])


@pytest.fixture
def app_module(db, monkeypatch):
    import elogim.app as app_module

    monkeypatch.setattr(app_module, "SYNC_TOKEN", TOKEN)
    monkeypatch.setattr(app_module, "_sync_if_stale", lambda *a, **k: None)
    # A real deploy: alice runs the league, nobody else is an admin.
    monkeypatch.setattr(app_module, "OPEN_ADMIN", False)
    monkeypatch.setattr(app_module, "ADMIN_USERS", {"alice"})
    app_module.app.config["TESTING"] = True
    return app_module


def test_the_standings_pane_says_who_is_in_without_saying_which_side(app_module, week):
    c = app_module.app.test_client()
    with c.session_transaction() as sess:
        sess["user_id"] = week["alice"]["id"]
    body = c.get(f"/week/{WEEK}").data.decode()
    assert "Who&#39;s in" in body or "Who's in" in body
    assert "1/3 all set" in body
    assert "0/2" in body and "1/2" in body


def _signed_in(app_module, user):
    c = app_module.app.test_client()
    with c.session_transaction() as sess:
        sess["user_id"] = user["id"]
    return c


def test_other_players_never_see_who_is_behind(app_module, week):
    c = _signed_in(app_module, week["bob"])
    body = c.get(f"/week/{WEEK}").data.decode()
    assert "Who&#39;s in" not in body and "Who's in" not in body
    assert "all set" not in body
    assert c.get("/picks/status").status_code == 403


def test_an_admin_can_read_the_status(app_module, week):
    body = _signed_in(app_module, week["alice"]).get("/picks/status").get_json()
    assert body["done"] == 1


def test_the_status_endpoint_needs_the_token_or_a_login(app_module, week):
    c = app_module.app.test_client()
    assert c.get("/picks/status").status_code == 302
    assert c.get("/picks/status?token=wrong").status_code == 302

    body = c.get("/picks/status", headers={"Authorization": f"Bearer {TOKEN}"}).get_json()
    assert body["week"] == WEEK
    assert [p["username"] for p in body["players"] if p["missing"]] == ["cara", "bob"]
    # Never the side anyone took.
    assert "picked_team" not in str(body) and "home_prob" not in str(body)
