"""The sync paths must pull the UPCOMING weeks, not just the current one.

`/sync` syncs whatever week ESPN currently names. On kickoff day that is
usually a slate which is already final, so the week people actually need to
pick would never appear on its own. Every sync now also pulls the next
SYNC_AHEAD_WEEKS schedules -- one was enough only for someone who opened the
app every Sunday, and left anyone picking further out with nothing on the
board.
"""

import os

import pytest

import elogim.data as data
from elogim.data import get_db, init_db
from elogim.weeks import next_week, upcoming_weeks

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["game_live", "picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]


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


# --- the mapping itself ---

@pytest.mark.parametrize(
    "week,expected",
    [
        (-4, -3),   # Hall of Fame -> Preseason 1
        (-3, -2),
        (-2, -1),   # Preseason 2 -> Preseason 3
        (-1, 1),    # preseason ends -> regular Week 1, skipping the unused 0
        (1, 2),
        (17, 18),
        (18, 19),   # Week 18 -> Wild Card
        (21, 22),
        (22, 23),   # Pro Bowl -> Super Bowl
        (23, None), # nothing after the Super Bowl
    ],
)
def test_next_week(week, expected):
    assert next_week(week) == expected


def test_next_week_never_returns_the_unused_week_zero():
    assert all(next_week(w) != 0 for w in range(-4, 24))


@pytest.mark.parametrize(
    "week,count,expected",
    [
        (3, 2, [4, 5]),
        (-1, 2, [1, 2]),    # preseason ends -> Week 1, skipping the unused 0
        (17, 2, [18, 19]),  # into the postseason
        (22, 2, [23]),      # only the Super Bowl is left
        (23, 2, []),        # nothing follows it
        (3, 0, []),
    ],
)
def test_upcoming_weeks(week, count, expected):
    assert upcoming_weeks(week, count) == expected


def test_upcoming_weeks_never_runs_past_the_super_bowl():
    """Asking for more weeks than the season has left must stop, not wrap
    into next year: a February request for postseason week 9 is not a week."""
    from elogim.weeks import MAX_WEEK

    assert all(w <= MAX_WEEK for w in upcoming_weeks(20, 10))
    assert upcoming_weeks(20, 10) == [21, 22, 23]


# --- the sync path pulls it ---

def test_sync_also_fetches_the_upcoming_week(db, monkeypatch):
    """The whole point: an admin should not have to fetch a week by hand to
    make the next slate pickable."""
    import elogim.espn as espn

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        return [{
            "espn_id": f"{season_type}-{week}-1",
            "home_team": "KC", "away_team": "BAL",
            "home_score": None, "away_score": None,
            "kickoff": "2026-08-21T00:00Z", "status": "STATUS_SCHEDULED",
            "neutral": False, "season_type": season_type,
        }]

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 2)
    )

    from elogim.app import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        with c.session_transaction() as s:
            from elogim.data import create_player
            conn = get_db()
            s["user_id"] = create_player(conn, "alex", "1234")["id"]
            conn.close()
        resp = c.post("/sync")
        assert resp.status_code == 200, resp.data

    assert (3, 2) in fetched, "current week not synced"
    assert (4, 2) in fetched, "upcoming week not synced -- this is the bug"
    assert (5, 2) in fetched, "only one week ahead -- picking a fortnight out breaks"

    weeks = {r["week"] for r in db.execute("SELECT DISTINCT week FROM games").fetchall()}
    assert {3, 4, 5} <= weeks
    assert all(w >= 1 for w in weeks)


def test_a_failure_on_the_upcoming_week_does_not_fail_the_sync(db, monkeypatch):
    """The current week's scores matter more than next week's schedule."""
    import elogim.espn as espn

    def fake_fetch(season, week, season_type=2, timeout=15):
        if week == 4:
            raise RuntimeError("ESPN is having a moment")
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 2)
    )

    from elogim.app import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        with c.session_transaction() as s:
            from elogim.data import create_player
            conn = get_db()
            s["user_id"] = create_player(conn, "alex", "1234")["id"]
            conn.close()
        assert c.post("/sync").status_code == 200


def test_the_poller_keeps_a_couple_of_future_weeks_on_the_board(db, monkeypatch):
    """Nobody has to press Sync for this: the five-minute poller pulls the
    upcoming slates too, so a week is pickable long before it kicks off."""
    import elogim.espn as espn

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)

    from elogim.app import _sync_upcoming_weeks, SYNC_AHEAD_WEEKS

    _sync_upcoming_weeks(db, 2026, 3)

    assert [w for w, _ in fetched] == [4, 5]
    assert len(fetched) == SYNC_AHEAD_WEEKS


def test_one_bad_upcoming_week_does_not_cost_us_the_next_one(db, monkeypatch):
    """A week ESPN has no data for yet must not end the loop before the week
    after it, or a single gap freezes everything behind it."""
    import elogim.espn as espn

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        if week == 4:
            raise RuntimeError("ESPN is having a moment")
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)

    from elogim.app import _sync_upcoming_weeks

    _sync_upcoming_weeks(db, 2026, 3)

    assert (5, 2) in fetched, "the second week ahead was lost to the first one failing"


# --- the page load fills a gap the cron left ---

def _client(db):
    from elogim.app import app
    from elogim.data import create_player

    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = create_player(db, "alex", "1234")["id"]
    return c


def test_opening_the_site_pulls_an_upcoming_week_that_is_missing(db, monkeypatch):
    """DEPLOY.md records whole days where the cron never woke the instance.
    If that eats the window a slate would have arrived in, the first person
    to open the site should not find an empty board."""
    import elogim.espn as espn

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 2)
    )

    assert _client(db).get("/").status_code == 200
    assert (4, 2) in fetched, "the missing slate was never pulled"


def test_opening_the_site_does_not_re_pull_a_schedule_already_on_record(db, monkeypatch):
    """This runs inside somebody's page load. A week we already hold is not
    worth the wait -- the poller and the cron re-pull those."""
    import elogim.espn as espn

    for week in (4, 5):
        db.execute(
            """INSERT INTO games (season, week, home_team, away_team, completed,
                                  espn_id, season_type)
               VALUES (2026, ?, 'KC', 'BAL', 0, ?, 2)""",
            (week, f"w{week}"),
        )
    db.commit()

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 2)
    )

    assert _client(db).get("/").status_code == 200
    assert [w for w, _ in fetched] == [3], "a page load paid for a schedule it already had"


def test_a_page_load_pulls_at_most_one_missing_week(db, monkeypatch):
    """Bounded on purpose: the wait is a real person's. The second gap is
    filled by the next visit, the poller, or the cron."""
    import elogim.espn as espn

    fetched = []

    def fake_fetch(season, week, season_type=2, timeout=15):
        fetched.append((week, season_type))
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    monkeypatch.setattr(
        "elogim.espn.get_current_nfl_week", lambda timeout=10: (2026, 3, 2)
    )

    assert _client(db).get("/").status_code == 200
    # The live week (score-only) and exactly one schedule.
    assert [w for w, _ in fetched] == [3, 4]
