"""The poller must leave the database alone while the scoreboard stands still.

The database is Neon, which suspends after five idle minutes and bills by
the hour it is awake. The poller runs every five minutes whenever the app
is up, so a poll that always writes keeps Neon awake for as long as the app
is -- measured at 67.9 CU-hours by 2026-09-24, on pace for ~87 of the free
plan's 100. These pin the rule in
elogim/tasks.py::_needs_db: write when ESPN shows something new, and
otherwise only every QUIET_RESYNC.
"""

import os
from datetime import timedelta

import pytest

import elogim.data as data
import elogim.tasks as tasks
from elogim.data import get_db, get_setting, init_db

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


class Scoreboard:
    """A stand-in for ESPN whose current week can be edited between polls."""

    def __init__(self, monkeypatch, espn_week=(2026, 3, 2)):
        import elogim.espn as espn

        self.home_score = None
        self.status = "STATUS_SCHEDULED"
        self.fetches = 0
        monkeypatch.setattr(espn, "fetch_week", self.fetch)
        monkeypatch.setattr(espn, "get_current_nfl_week", lambda timeout=10: espn_week)

    def fetch(self, season, week, season_type=2, timeout=15):
        self.fetches += 1
        if week != 3:
            return []
        return [{
            "espn_id": "g1",
            "home_team": "KC", "away_team": "BAL",
            "home_score": self.home_score,
            "away_score": None if self.home_score is None else 0,
            "kickoff": "2026-09-20T17:00Z", "status": self.status,
            "neutral": False, "season_type": season_type,
        }]


def count_connections(monkeypatch):
    opened = []
    real = tasks.get_db

    def counting():
        opened.append(1)
        return real()

    monkeypatch.setattr(tasks, "get_db", counting)
    return opened


def test_the_first_poll_writes(db, monkeypatch):
    Scoreboard(monkeypatch)
    tasks.poll_scores()
    assert get_setting(db, "last_score_sync")


def test_an_unchanged_scoreboard_does_not_open_the_database(db, monkeypatch):
    Scoreboard(monkeypatch)
    tasks.poll_scores()
    opened = count_connections(monkeypatch)

    tasks.poll_scores()
    tasks.poll_scores()

    assert opened == [], "a poll with nothing to write woke the database"


def test_a_score_change_is_written_on_the_next_poll(db, monkeypatch):
    board = Scoreboard(monkeypatch)
    tasks.poll_scores()
    opened = count_connections(monkeypatch)

    board.status, board.home_score = "STATUS_IN_PROGRESS", 7
    tasks.poll_scores()

    assert opened == [1], "a live score waited for the quiet resync"


def test_the_poll_writes_the_scoreboard_it_fingerprinted(db, monkeypatch):
    """One request per poll. ESPN is behind a CDN, so a second request can
    come back older than the first -- here, still in progress after the
    first said final. Writing the older answer while recording the newer
    one's fingerprint left the game unfinished until QUIET_RESYNC, with page
    loads and cron pings trusting the poller the whole time."""
    import elogim.espn as espn

    board = Scoreboard(monkeypatch)
    db.execute(
        "INSERT INTO games (season, week, home_team, away_team, kickoff, espn_id, completed) "
        "VALUES (2026, 3, 'KC', 'BAL', '2026-09-20T17:00Z', 'g1', 0)"
    )
    db.commit()
    tasks.poll_scores()

    answers = iter([("STATUS_FINAL", 24), ("STATUS_IN_PROGRESS", 21)])

    def lagging_edge(*a, **k):
        board.status, board.home_score = next(answers, ("STATUS_FINAL", 24))
        return board.fetch(*a, **k)

    monkeypatch.setattr(espn, "fetch_week", lagging_edge)
    tasks.poll_scores()
    tasks.poll_scores()

    row = db.execute("SELECT completed, home_score FROM games WHERE espn_id = 'g1'").fetchone()
    assert (row["completed"], row["home_score"]) == (1, 24)


def test_a_quiet_scoreboard_is_still_rechecked_every_few_hours(db, monkeypatch):
    """Upcoming schedules and corrections to other weeks are not in the
    fingerprint, so a stretch with no scoring must not mean no syncing."""
    Scoreboard(monkeypatch)
    tasks.poll_scores()
    opened = count_connections(monkeypatch)

    monkeypatch.setattr(tasks, "_last_db_sync", tasks._last_db_sync - tasks.QUIET_RESYNC)
    tasks.poll_scores()

    assert opened == [1]


def test_a_failed_write_is_retried_rather_than_remembered(db, monkeypatch):
    import elogim.espn as espn

    Scoreboard(monkeypatch)
    real_sync = espn.sync_scores
    broken = [True]

    def flaky_sync(*a, **k):
        if broken[0]:
            raise RuntimeError("database went away")
        return real_sync(*a, **k)

    monkeypatch.setattr(espn, "sync_scores", flaky_sync)
    tasks.poll_scores()
    assert not tasks.confirmed_fresh_within(timedelta(minutes=10))

    broken[0] = False
    opened = count_connections(monkeypatch)
    tasks.poll_scores()
    assert opened == [1], "the scoreboard that failed to save was treated as saved"
    assert tasks.confirmed_fresh_within(timedelta(minutes=10))


def test_the_offseason_never_opens_the_database(db, monkeypatch):
    Scoreboard(monkeypatch, espn_week=(2026, 1, 4))
    opened = count_connections(monkeypatch)
    tasks.poll_scores()
    assert opened == []


def test_a_page_load_trusts_a_recent_quiet_poll(db, monkeypatch):
    """Otherwise every page load in a quiet stretch syncs inline: the quiet
    poll skipped last_score_sync along with everything else."""
    board = Scoreboard(monkeypatch)
    tasks.poll_scores()
    monkeypatch.setattr(tasks, "_last_db_sync", tasks._last_db_sync - timedelta(hours=1))
    data.set_setting(db, "last_score_sync", "2000-01-01T00:00:00+00:00")
    db.commit()
    tasks.poll_scores()  # quiet: confirms without writing
    before = board.fetches

    from elogim.app import _sync_if_stale

    _sync_if_stale(db)
    assert board.fetches == before, "the page load re-fetched what the poller had just confirmed"


# --- the cron's /sync pings rest too ---

@pytest.fixture
def cron(db, monkeypatch):
    """A token-holding cron client, counting the connections it opens."""
    import elogim.app as app_mod

    monkeypatch.setattr(app_mod, "SYNC_TOKEN", "tok")
    app_mod.app.config["TESTING"] = True
    opened = []
    real = app_mod.get_db

    def counting():
        opened.append(1)
        return real()

    monkeypatch.setattr(app_mod, "get_db", counting)
    client = app_mod.app.test_client()

    def ping(method="get"):
        return getattr(client, method)("/sync", headers={"Authorization": "Bearer tok"})

    return app_mod, ping, opened


def test_a_cron_ping_rests_while_the_poller_is_current(cron, monkeypatch):
    """The pings keep the instance awake every 5-10 minutes; opening a
    connection for each one kept Neon awake with it."""
    app_mod, ping, opened = cron
    Scoreboard(monkeypatch)
    assert ping().get_json()["ok"]  # first ping after a wake: the full sync
    tasks.poll_scores()
    opened.clear()

    resp = ping()

    assert resp.status_code == 200
    assert resp.get_json().get("rested")
    assert opened == [], "a resting ping still opened the database"


def test_the_first_ping_after_a_wake_always_syncs(cron, monkeypatch):
    app_mod, ping, opened = cron
    Scoreboard(monkeypatch)
    tasks.poll_scores()

    assert not ping().get_json().get("rested"), "no full sync on record yet"


def test_a_ping_does_the_full_sync_again_after_quiet_resync(cron, monkeypatch):
    """Backfill, predictions, Elo snapshots and last_espn_ok only come from
    /sync, and the freshness alarm reads the last of those."""
    app_mod, ping, opened = cron
    Scoreboard(monkeypatch)
    ping()
    tasks.poll_scores()
    monkeypatch.setattr(
        app_mod, "_last_full_cron_sync", app_mod._last_full_cron_sync - tasks.QUIET_RESYNC
    )

    assert not ping().get_json().get("rested")


def test_a_ping_does_not_rest_on_a_stale_poller(cron, monkeypatch):
    app_mod, ping, opened = cron
    Scoreboard(monkeypatch)
    ping()
    # The poller has not confirmed anything in this process.
    assert not ping().get_json().get("rested")


def test_the_admin_button_never_rests(cron, monkeypatch):
    """A person pressing Sync wants it done now."""
    app_mod, ping, opened = cron
    Scoreboard(monkeypatch)
    ping()
    tasks.poll_scores()

    assert not ping("post").get_json().get("rested")


# --- other writers, and writes the poll could not finish ---

def test_a_full_sync_that_unfinishes_a_game_is_repaired_by_the_next_poll(db, cron, monkeypatch):
    """/sync's sync_week overwrites finished games too, so a lagging ESPN
    answer there marks a final game unfinished. ESPN then agrees with the
    poller's fingerprint again; the poller must write anyway, not wait for
    QUIET_RESYNC with the cron pings and page loads trusting it."""
    import elogim.espn as espn
    from elogim.app import _sync_if_stale

    app_mod, ping, opened = cron
    board = Scoreboard(monkeypatch)
    db.execute(
        "INSERT INTO games (season, week, home_team, away_team, kickoff, espn_id, completed) "
        "VALUES (2026, 3, 'KC', 'BAL', '2026-09-20T17:00Z', 'g1', 0)"
    )
    db.commit()
    board.status, board.home_score = "STATUS_FINAL", 24
    tasks.poll_scores()

    lag = [("STATUS_IN_PROGRESS", 21)]

    def lagging_edge(*a, **k):
        if lag and a[1] == 3:
            board.status, board.home_score = lag.pop()
            games = board.fetch(*a, **k)
            board.status, board.home_score = "STATUS_FINAL", 24
            return games
        return board.fetch(*a, **k)

    monkeypatch.setattr(espn, "fetch_week", lagging_edge)
    ping()  # the full sync, served the older answer
    assert db.execute("SELECT completed FROM games WHERE espn_id = 'g1'").fetchone()["completed"] == 0

    tasks.poll_scores()
    ping()
    _sync_if_stale(db)
    db.commit()

    row = db.execute("SELECT completed, home_score FROM games WHERE espn_id = 'g1'").fetchone()
    assert (row["completed"], row["home_score"]) == (1, 24), "the final game stayed unfinished"


def test_a_sync_during_a_poll_leaves_the_fingerprint_unrecorded(db, monkeypatch):
    """/sync can overwrite the week between the poll's write and its
    bookkeeping; the fingerprint would then vouch for rows it never saw."""
    import elogim.espn as espn

    Scoreboard(monkeypatch)
    real_sync = espn.sync_scores

    def sync_then_overwritten(*a, **k):
        result = real_sync(*a, **k)
        tasks.forget_last_write()  # /sync finishing in another thread
        return result

    monkeypatch.setattr(espn, "sync_scores", sync_then_overwritten)
    tasks.poll_scores()
    monkeypatch.setattr(espn, "sync_scores", real_sync)

    opened = count_connections(monkeypatch)
    tasks.poll_scores()
    assert opened == [1]


def refuse_next_week(monkeypatch, board):
    """Serve week 4 only once the returned switch is flipped off."""
    import elogim.espn as espn

    refuse = [True]

    def fetch(season, week, season_type=2, timeout=15):
        if week == 4:
            if refuse[0]:
                raise espn.EspnUnavailable("rate limited")
            return [{
                "espn_id": "g4", "home_team": "BUF", "away_team": "MIA",
                "home_score": None, "away_score": None,
                "kickoff": "2026-09-27T17:00Z", "status": "STATUS_SCHEDULED",
                "neutral": False, "season_type": season_type,
            }]
        return board.fetch(season, week, season_type, timeout)

    monkeypatch.setattr(espn, "fetch_week", fetch)
    return refuse


def five_minutes_pass(monkeypatch):
    """Move the poller's clocks back one poll interval."""
    step = timedelta(minutes=5)
    monkeypatch.setattr(tasks, "_last_db_sync", tasks._last_db_sync - step)
    if tasks._upcoming_retry_at is not None:
        monkeypatch.setattr(tasks, "_upcoming_retry_at", tasks._upcoming_retry_at - step)


def test_an_upcoming_week_that_failed_is_retried_on_the_next_poll(db, monkeypatch):
    """The upcoming schedules are not in the fingerprint, so a pull that
    failed would otherwise wait for QUIET_RESYNC -- with the page loads,
    which pull a missing week themselves, trusting the quiet poll."""
    board = Scoreboard(monkeypatch)
    refuse = refuse_next_week(monkeypatch, board)
    tasks.poll_scores()
    assert not db.execute("SELECT 1 FROM games WHERE espn_id = 'g4'").fetchone()

    refuse[0] = False
    five_minutes_pass(monkeypatch)
    opened = count_connections(monkeypatch)
    tasks.poll_scores()

    assert opened == [1], "the failed pull waited for QUIET_RESYNC"
    assert db.execute("SELECT 1 FROM games WHERE espn_id = 'g4'").fetchone(), (
        "next week's schedule never arrived"
    )
    assert tasks._upcoming_retry_at is None


def test_an_upcoming_week_that_keeps_failing_backs_off(db, monkeypatch):
    """A pull that fails every time must not keep Neon awake: retries go
    5, 10, 20... minutes apart, and the polls between them stay quiet."""
    board = Scoreboard(monkeypatch)
    refuse_next_week(monkeypatch, board)
    tasks.poll_scores()  # first failure; retry due in 5 minutes
    opened = count_connections(monkeypatch)

    writes_at = []
    for minute in range(5, 65, 5):  # an hour of polls
        five_minutes_pass(monkeypatch)
        before = len(opened)
        tasks.poll_scores()
        if len(opened) > before:
            writes_at.append(minute)

    # Measured from the first failure at 0: retries after 5, 10 and 20
    # more minutes, then the next is 40 minutes out, past this hour.
    assert writes_at == [5, 15, 35]
    assert tasks.confirmed_fresh_within(timedelta(minutes=10)), (
        "a failing next-week pull stopped the poller vouching for the current week"
    )


def test_the_admin_week_sync_makes_the_next_poll_write(db, monkeypatch):
    """/sync-week overwrites finished games just as /sync does."""
    from elogim.app import app
    from elogim.data import get_or_create_user

    Scoreboard(monkeypatch)
    tasks.poll_scores()
    alice = get_or_create_user(db, "alice")
    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        assert client.post("/sync-week/3").status_code == 200

    opened = count_connections(monkeypatch)
    tasks.poll_scores()
    assert opened == [1]


def test_a_page_load_sync_makes_the_next_poll_write(db, monkeypatch):
    """A page load's own ESPN answer can be older than the poller's (a live
    score going backwards); the poller must not keep vouching for it."""
    from elogim.app import _sync_if_stale

    Scoreboard(monkeypatch)
    tasks.poll_scores()
    monkeypatch.setattr(tasks, "_confirmed_fresh_at", None)  # the poller fell behind
    data.set_setting(db, "last_score_sync", "2000-01-01T00:00:00+00:00")
    db.commit()
    _sync_if_stale(db)

    opened = count_connections(monkeypatch)
    tasks.poll_scores()
    assert opened == [1]
