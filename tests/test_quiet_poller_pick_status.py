"""Who's in and /picks/status alongside the quiet poller and resting pings.

test_pick_status.py stubs out _sync_if_stale; these do not. Real
before_request, real page-load sync, real poller, with only ESPN faked, so
they cover the places the two meet: the token bypass /picks/status shares
with /sync, page loads that trust a quiet poll, and a week rollover the
poller only writes when its fingerprint moves."""

import os
from datetime import datetime, timedelta, timezone

import pytest

import elogim.data as data
import elogim.espn as espn
import elogim.tasks as tasks
from elogim.data import create_player, get_db, init_db, make_pick

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")
ALL_TABLES = ["picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]
TOKEN = "tok"
NOW = datetime.now(timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%MZ")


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


class Espn:
    """Week 3: one game played (final), one tomorrow. Week 4: two next week."""

    def __init__(self, monkeypatch):
        self.week = 3
        self.fetches = 0
        self.lag = None  # (espn_id, status) served once
        self.games = {
            3: [
                self.g("w3a", "KC", "BAL", NOW - timedelta(hours=20), "STATUS_FINAL", 24),
                self.g("w3b", "WAS", "TB", NOW + timedelta(days=1), "STATUS_SCHEDULED", None),
            ],
            4: [
                self.g("w4a", "GB", "CHI", NOW + timedelta(days=7), "STATUS_SCHEDULED", None),
                self.g("w4b", "BUF", "MIA", NOW + timedelta(days=8), "STATUS_SCHEDULED", None),
            ],
        }
        monkeypatch.setattr(espn, "fetch_week", self.fetch)
        monkeypatch.setattr(espn, "get_current_nfl_week", lambda timeout=10: (2026, self.week, 2))

    @staticmethod
    def g(gid, home, away, ko, status, score):
        return {
            "espn_id": gid, "home_team": home, "away_team": away,
            "home_score": score, "away_score": None if score is None else 0,
            "kickoff": iso(ko), "status": status, "neutral": False, "season_type": 2,
        }

    def fetch(self, season, week, season_type=2, timeout=15):
        self.fetches += 1
        games = [dict(x) for x in self.games.get(week, [])]
        if self.lag:
            for x in games:
                if x["espn_id"] == self.lag[0]:
                    x["status"] = self.lag[1]
                    self.lag = None
        return games


@pytest.fixture
def league(db, monkeypatch):
    import elogim.app as app_mod

    monkeypatch.setattr(app_mod, "SYNC_TOKEN", TOKEN)
    monkeypatch.setattr(app_mod, "OPEN_ADMIN", False)
    monkeypatch.setattr(app_mod, "ADMIN_USERS", {"alice"})
    app_mod.app.config["TESTING"] = True
    board = Espn(monkeypatch)

    client = app_mod.app.test_client()
    cron = lambda: client.get("/sync", headers={"Authorization": f"Bearer {TOKEN}"}).get_json()  # noqa: E731
    first = cron()  # first ping after a wake: the full sync pulls weeks 3-5
    assert not first.get("rested") and first["ok"]
    tasks.poll_scores()

    players = {n: create_player(db, n, c) for n, c in (("alice", "1111"), ("bob", "2222"), ("cara", "3333"))}
    open_game = db.execute("SELECT id FROM games WHERE espn_id = 'w3b'").fetchone()["id"]
    make_pick(db, players["alice"]["id"], open_game, 0.5)
    db.commit()

    def status():
        return app_mod.app.test_client().get(
            "/picks/status", headers={"Authorization": f"Bearer {TOKEN}"}
        ).get_json()

    def page(user):
        c = app_mod.app.test_client()
        with c.session_transaction() as sess:
            sess["user_id"] = players[user]["id"]
        resp = c.get("/")
        assert resp.status_code == 200
        return resp.data.decode()

    return {"board": board, "cron": cron, "status": status, "page": page, "app": app_mod}


def has_whos_in(body):
    return "Who&#39;s in" in body or "Who's in" in body


def test_status_answers_with_data_while_the_sync_pings_rest(league):
    assert league["cron"]().get("rested"), "setup: the /sync ping should be resting"

    body = league["status"]()
    assert "rested" not in body, "/picks/status was answered by the /sync resting shortcut"
    assert body["week"] == 3 and body["open_games"] == 1
    assert [p["username"] for p in body["players"] if p["missing"]] == ["bob", "cara"]

    assert league["cron"]().get("rested"), "reading /picks/status stopped the pings resting"


def test_admin_sees_whos_in_on_a_quiet_page_load_without_an_espn_call(league, db, monkeypatch):
    """An hour into a quiet stretch: the poller's last write, and so
    last_score_sync, is old, but it confirmed the board a moment ago."""
    board = league["board"]
    monkeypatch.setattr(tasks, "_last_db_sync", tasks._last_db_sync - timedelta(hours=1))
    data.set_setting(db, "last_score_sync", (NOW - timedelta(hours=1)).isoformat())
    db.commit()
    tasks.poll_scores()  # quiet: nothing moved
    before = board.fetches

    body = league["page"]("alice")
    assert has_whos_in(body) and "1/3 all set" in body
    assert board.fetches == before, "the page load re-synced what the poller had just confirmed"
    assert not has_whos_in(league["page"]("bob"))


def test_admin_page_with_a_stale_poller_syncs_then_shows_whos_in(league, db, monkeypatch):
    board = league["board"]
    monkeypatch.setattr(tasks, "_confirmed_fresh_at", None)
    data.set_setting(db, "last_score_sync", "2000-01-01T00:00:00+00:00")
    db.commit()
    before = board.fetches

    body = league["page"]("alice")
    assert board.fetches > before, "a stale page load should catch up from ESPN"
    assert has_whos_in(body) and "1/3 all set" in body

    opened = []
    real = tasks.get_db
    monkeypatch.setattr(tasks, "get_db", lambda: opened.append(1) or real())
    tasks.poll_scores()
    assert opened == [1], "the page-load sync did not hand the next write back to the poller"


def test_status_follows_the_week_rollover_after_a_quiet_stretch(league):
    board = league["board"]
    tasks.poll_scores()
    tasks.poll_scores()  # quiet
    board.games[3][1].update(status="STATUS_FINAL", home_score=17, away_score=3)
    board.week = 4
    tasks.poll_scores()  # new week, new fingerprint: writes current_week

    body = league["status"]()
    assert body["week"] == 4 and body["open_games"] == 2
    assert all(p["missing"] == 2 for p in body["players"])


def test_a_lagging_full_sync_does_not_reopen_a_played_game_for_picking(league, monkeypatch):
    """/sync's lag can mark w3a unfinished for a poll; its kickoff has passed,
    so it must stay out of Who's in either way, and the next poll repairs it."""
    app_mod = league["app"]
    monkeypatch.setattr(app_mod, "_last_full_cron_sync", None)  # next ping does the full sync
    league["board"].lag = ("w3a", "STATUS_IN_PROGRESS")
    assert not league["cron"]().get("rested")

    assert league["status"]()["open_games"] == 1
    tasks.poll_scores()
    conn = get_db()
    assert conn.execute("SELECT completed FROM games WHERE espn_id = 'w3a'").fetchone()["completed"] == 1
    conn.close()
