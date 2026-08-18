"""One Sync button has to catch the whole season up.

The page used to carry two controls: "Sync ESPN" for whatever week ESPN was
naming, and a week picker + "Fetch" for anything else. Choosing between them
was the admin's problem, and past weeks that had never been pulled stayed
missing until someone fetched each one by hand. `/sync` now pulls the week in
progress, the following week's schedule, and any earlier week still missing
results — while staying cheap enough for a cron that runs every ten minutes.
"""

import os

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, init_db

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


def _final_game(db, season, week, espn_id, home="KC", away="BAL"):
    """A game already on record with a final score, i.e. nothing left to pull."""
    db.execute(
        """INSERT INTO games
           (season, week, home_team, away_team, home_score, away_score,
            completed, espn_id, season_type)
           VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)""",
        (season, week, home, away, 24, 17, espn_id, 1 if week < 0 else 2),
    )
    db.commit()


@pytest.fixture
def espn(monkeypatch):
    """ESPN says we are in preseason week 3 (internal -2), and has one
    scheduled game for every week asked for. Records what was requested."""
    import elogim.espn as espn_module

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        return [
            {
                "espn_id": f"{season}-{season_type}-{week}",
                "home_team": "KC",
                "away_team": "BAL",
                "home_score": None,
                "away_score": None,
                "kickoff": "2026-08-21T00:00Z",
                "status": "STATUS_SCHEDULED",
                "neutral": False,
                "season_type": season_type,
            }
        ]

    monkeypatch.setattr(espn_module, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 1)
    )
    return fetched


@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        with c.session_transaction() as sess:
            conn = get_db()
            sess["user_id"] = create_player(conn, "alex", "1234")["id"]
            conn.close()
        yield c


def test_sync_backfills_past_weeks_that_were_never_pulled(db, espn, client):
    """"Show past results" without anyone fetching week by week."""
    resp = client.post("/sync")
    assert resp.status_code == 200, resp.data

    weeks = {r["week"] for r in db.execute("SELECT DISTINCT week FROM games").fetchall()}
    # -4 Hall of Fame and -3 Preseason 1 are in the past, -2 is in progress,
    # -1 is next. All four arrive from one press.
    assert weeks == {-4, -3, -2, -1}
    assert resp.get_json()["weeks"] == [-4, -3, -2, -1]


def test_sync_skips_past_weeks_that_are_already_complete(db, espn, client):
    """The cron hits /sync every ten minutes during game windows; re-pulling
    settled history on each one would be a request per week, forever."""
    _final_game(db, 2026, -4, "hof-1")
    _final_game(db, 2026, -3, "pre1-1")

    client.post("/sync")

    # ESPN preseason weeks 1 and 2 are internal -4 and -3.
    assert (1, 1) not in espn
    assert (2, 1) not in espn
    # The week in progress (ESPN 3) and the next one (ESPN 4) are always pulled.
    assert (3, 1) in espn
    assert (4, 1) in espn


def test_sync_re_pulls_a_past_week_that_is_missing_results(db, espn, client):
    """A week whose games are on record but not final is exactly the case
    "show past results" is about — a slate that was fetched before kickoff
    and never updated with its scores."""
    db.execute(
        """INSERT INTO games (season, week, home_team, away_team, completed,
                              espn_id, season_type)
           VALUES (?, ?, ?, ?, 0, ?, 1)""",
        (2026, -4, "KC", "BAL", "hof-1"),
    )
    db.commit()

    client.post("/sync")
    assert (1, 1) in espn, "an unfinished past week must be pulled again"


def test_a_long_backlog_is_spread_across_calls(db, monkeypatch, client):
    """A season's worth of never-synced weeks in one request would outrun the
    cron's 90-second budget, so /sync pulls a bounded slice and says how many
    it left behind."""
    import elogim.app as app_module
    import elogim.espn as espn_module

    monkeypatch.setattr(espn_module, "fetch_week", lambda *a, **k: [])
    # Regular-season week 10: weeks -4..9 are all unsynced, well past the cap.
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 10, 2)
    )

    data_ = client.post("/sync").get_json()
    assert len(data_["weeks"]) == app_module.MAX_BACKFILL_WEEKS + 2  # + current + next
    assert data_["remaining"] > 0


def test_one_bad_week_does_not_cost_us_the_live_one(db, monkeypatch, client):
    """Elo and scores for the week in progress matter more than any backfill,
    so a week that blows up must not end the loop before reaching it."""
    import elogim.espn as espn_module

    def fake_fetch(season, week, season_type=2, timeout=15):
        if (week, season_type) == (1, 1):  # internal -4, first in the backlog
            raise RuntimeError("ESPN is having a moment")
        return [
            {
                "espn_id": f"{season_type}-{week}",
                "home_team": "KC",
                "away_team": "BAL",
                "home_score": 21,
                "away_score": 10,
                "kickoff": "2026-08-21T00:00Z",
                "status": "STATUS_FINAL",
                "neutral": False,
                "season_type": season_type,
            }
        ]

    monkeypatch.setattr(espn_module, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 1)
    )

    resp = client.post("/sync")
    assert resp.status_code == 200, resp.data
    assert resp.get_json()["weeks"] == [-3, -2, -1]

    weeks = {r["week"] for r in db.execute("SELECT DISTINCT week FROM games").fetchall()}
    assert -2 in weeks, "the live week was lost to an earlier week's failure"


def test_backfilled_preseason_still_leaves_elo_alone(db, espn, client, monkeypatch):
    """Backfilling now touches weeks the old /sync never reached, so the
    preseason Elo guard has to hold across all of them."""
    import elogim.espn as espn_module

    def final_fetch(season, week, season_type=2, timeout=15):
        return [
            {
                "espn_id": f"{season_type}-{week}",
                "home_team": "KC",
                "away_team": "BAL",
                "home_score": 31,
                "away_score": 3,
                "kickoff": "2026-08-21T00:00Z",
                "status": "STATUS_FINAL",
                "neutral": False,
                "season_type": season_type,
            }
        ]

    monkeypatch.setattr(espn_module, "fetch_week", final_fetch)

    before = dict(db.execute("SELECT abbr, elo FROM teams").fetchall())
    client.post("/sync")
    after = dict(db.execute("SELECT abbr, elo FROM teams").fetchall())
    assert after == before
