"""A sync that reached nothing must not look like a sync that found nothing.

Three states used to be one. ESPN unreachable, ESPN answering with an empty
slate, and ESPN answering with games that had not changed all produced
`{"ok": true, "inserted": 0, ...}` and HTTP 200, so cron-job.org saw green
and nobody was told. Production logs for 2026-09-16 show 403s from ESPN's
edge against exactly that silence.

The worse half of the same bug was get_current_nfl_week answering
(this calendar year, 1, 2) when it could not ask. do_sync writes that back
through set_current_season_week, which has no monotonicity guard -- so an
outage in week 10 repointed the whole site at week 1. Since #10 the week
pointer is ESPN's alone and the admin button that could undo it is gone,
which makes this the load-bearing test in the file.
"""

import os
import sys

import pytest

import elogim.data as data
from elogim.data import create_player, get_db, get_setting, init_db, set_setting

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["game_live", "picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]

TOKEN = "s3cret-token"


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


@pytest.fixture(autouse=True)
def _evict_app_module():
    yield
    sys.modules.pop("elogim.app", None)


@pytest.fixture
def app_module(monkeypatch):
    for key in ("ELOGIM_ADMIN_USERS", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SECRET_KEY", "x" * 32)
    monkeypatch.setenv("ELOGIM_SYNC_TOKEN", TOKEN)
    sys.modules.pop("elogim.app", None)
    import elogim.app as mod

    mod.app.config["TESTING"] = True
    return mod


@pytest.fixture
def espn_down(monkeypatch):
    import elogim.espn as espn

    def _down(*a, **kw):
        raise espn.EspnUnavailable("403 from the edge")

    monkeypatch.setattr(espn, "get_current_nfl_week", _down)
    monkeypatch.setattr(espn, "fetch_week", _down)


@pytest.fixture
def espn_up(monkeypatch):
    import elogim.espn as espn

    monkeypatch.setattr(espn, "get_current_nfl_week", lambda timeout=10: (2026, 3, 2))
    monkeypatch.setattr(espn, "fetch_week", lambda *a, **k: [])


# --- the silent failure is no longer silent ---

def test_an_unreachable_espn_is_reported_in_the_body(db, app_module, espn_down):
    resp = app_module.app.test_client().get(f"/sync?token={TOKEN}")
    body = resp.get_json()
    assert body["espn_unavailable"] is True
    assert body["ok"] is False


def test_it_still_answers_200_so_the_cron_job_does_not_disable_itself(
    db, app_module, espn_down
):
    """The regression guard for the argument, not just the behaviour.

    A 5xx here would be the obvious way to get an email out of cron-job.org,
    and it would count towards its 25-consecutive-failure auto-disable. A
    long ESPN outage would switch the sync window off and leave it off after
    ESPN recovered -- see DEPLOY.md > Keep a cold-opening window under 25
    pings, which exists because that already happened twice. The alarm is the
    body and the recorded counter, read by the freshness workflow.
    """
    resp = app_module.app.test_client().get(f"/sync?token={TOKEN}")
    assert resp.status_code == 200


def test_the_week_pointer_is_not_moved_when_espn_cannot_be_asked(
    db, app_module, espn_down
):
    """The one that matters. set_current_season_week has no monotonicity
    guard, so writing a fabricated week 1 rewrote the season."""
    set_setting(db, "current_season", "2026")
    set_setting(db, "current_week", "10")
    db.commit()

    app_module.app.test_client().get(f"/sync?token={TOKEN}")

    assert get_setting(db, "current_week") == "10", "an ESPN outage moved the season"


def test_a_sync_that_reached_no_week_at_all_does_not_say_ok(db, app_module, monkeypatch):
    """The half of the original bug that survived the first fix.

    When the current-week call succeeds and then every sync_week is refused,
    the response used to read `{"ok": true, "espn_unavailable": 3, ...}`.
    That is this PR's own target state -- a sync that reached nothing --
    described with the word for a sync that found nothing. The body *is* the
    alarm here, since the status code stays 200 on purpose, so "ok" has to
    mean "we reached ESPN".
    """
    import elogim.espn as espn

    def refused(*a, **kw):
        raise espn.EspnUnavailable("403 from the edge")

    monkeypatch.setattr(espn, "get_current_nfl_week", lambda timeout=10: (2026, 3, 2))
    monkeypatch.setattr(espn, "fetch_week", refused)

    body = app_module.app.test_client().get(f"/sync?token={TOKEN}").get_json()

    assert body["espn_unavailable"] >= 1
    assert body["ok"] is False
    assert int(get_setting(db, app_module.ESPN_FAIL_COUNT_KEY)) == 1


def test_a_partial_failure_is_still_ok(db, app_module, espn_flaky):
    """The other side of it. Some weeks refused while others came back is the
    steady state ESPN's rate-limiting produces -- the board is current, and
    espn_unavailable carries the rest."""
    body = app_module.app.test_client().get(f"/sync?token={TOKEN}").get_json()

    assert body["ok"] is True
    assert body["espn_unavailable"] >= 1


def test_the_offseason_records_that_espn_answered(db, app_module, monkeypatch):
    """ESPN plainly answered -- it said "no season". Returning without
    recording it let last_espn_ok age unbounded from July to September, so
    any game left at completed = 0 kept upcoming_games above zero and the
    freshness alarm fired hourly all summer. A failure streak sitting at the
    threshold when the offseason began did the same thing on its own.
    """
    import elogim.espn as espn

    monkeypatch.setattr(espn, "get_current_nfl_week", lambda timeout=10: (2026, 1, 4))
    set_setting(db, app_module.ESPN_FAIL_COUNT_KEY, "9")
    db.commit()

    body = app_module.app.test_client().get(f"/sync?token={TOKEN}").get_json()

    assert body["ok"] is True
    assert get_setting(db, app_module.ESPN_OK_KEY), "the offseason recorded no freshness"
    assert int(get_setting(db, app_module.ESPN_FAIL_COUNT_KEY)) == 0


def test_a_page_load_during_an_outage_does_not_log_a_traceback(db, app_module, caplog):
    """_sync_if_stale is the highest-traffic sync path -- every page load past
    the ten-minute mark -- so through an outage it is the one that buries the
    log in tracebacks, which is the noise the other two handlers were added to
    stop. The conftest guard makes get_current_nfl_week raise EspnUnavailable,
    which is exactly the shape of the real thing.
    """
    import logging

    with caplog.at_level(logging.WARNING, logger="elogim.app"):
        app_module._sync_if_stale(db)

    outage = [r for r in caplog.records if "ESPN unreachable" in r.getMessage()]
    assert outage, "the outage was not logged at all"
    assert all(r.levelno == logging.WARNING for r in outage)
    assert not any(r.exc_info for r in caplog.records), "a page load wrote a traceback"


def test_a_failure_is_counted(db, app_module, espn_down):
    c = app_module.app.test_client()
    for _ in range(3):
        c.get(f"/sync?token={TOKEN}")
    assert int(get_setting(db, app_module.ESPN_FAIL_COUNT_KEY)) == 3


def test_a_success_clears_the_counter(db, app_module, espn_up):
    set_setting(db, app_module.ESPN_FAIL_COUNT_KEY, "7")
    db.commit()

    app_module.app.test_client().get(f"/sync?token={TOKEN}")

    assert int(get_setting(db, app_module.ESPN_FAIL_COUNT_KEY)) == 0
    assert get_setting(db, app_module.ESPN_OK_KEY), "a good sync recorded no freshness"


def test_last_espn_ok_is_not_written_when_espn_is_down(db, app_module, espn_down):
    """Otherwise the freshness signal reports on attempts rather than data,
    which is exactly the mistake last_score_sync already makes -- it is set
    before syncing, as a stampede guard."""
    app_module.app.test_client().get(f"/sync?token={TOKEN}")
    assert get_setting(db, app_module.ESPN_OK_KEY) is None


# --- the probe an external watcher reads ---

def test_the_probe_needs_the_token(db, app_module):
    assert app_module.app.test_client().get("/sync/freshness").status_code == 302


def test_the_probe_reports_freshness(db, app_module, espn_up):
    c = app_module.app.test_client()
    c.get(f"/sync?token={TOKEN}")

    body = c.get(f"/sync/freshness?token={TOKEN}").get_json()
    assert body["last_espn_ok"]
    assert body["last_espn_ok_age_seconds"] is not None
    assert body["last_espn_ok_age_seconds"] < 60
    assert body["consecutive_espn_failures"] == 0


def test_the_probe_reports_a_never_synced_database(db, app_module):
    body = app_module.app.test_client().get(f"/sync/freshness?token={TOKEN}").get_json()
    assert body["last_espn_ok"] is None
    assert body["last_espn_ok_age_seconds"] is None


def test_the_probe_reports_the_failure_run(db, app_module, espn_down):
    c = app_module.app.test_client()
    c.get(f"/sync?token={TOKEN}")
    c.get(f"/sync?token={TOKEN}")

    body = c.get(f"/sync/freshness?token={TOKEN}").get_json()
    assert body["consecutive_espn_failures"] == 2
    assert "403" in body["last_espn_failure"]


def test_the_probe_says_whether_there_is_anything_to_be_current_about(
    db, app_module, espn_up
):
    """So a watcher can tell a quiet June from a slate we have gone dark on."""
    body = app_module.app.test_client().get(f"/sync/freshness?token={TOKEN}").get_json()
    assert body["upcoming_games"] == 0

    from elogim.data import add_game

    set_setting(db, "current_season", "2026")
    add_game(db, 2026, 3, "KC", "BAL")
    db.commit()

    body = app_module.app.test_client().get(f"/sync/freshness?token={TOKEN}").get_json()
    assert body["upcoming_games"] == 1


def test_the_probe_does_not_itself_sync(db, app_module, espn_down):
    """It is a read. If it triggered a sync, a watcher polling it would be
    driving the thing it is measuring."""
    app_module.app.test_client().get(f"/sync/freshness?token={TOKEN}")
    assert get_setting(db, app_module.ESPN_FAIL_COUNT_KEY) in (None, "0")


# --- a partial failure is not a blackout ---

@pytest.fixture
def espn_flaky(monkeypatch):
    """ESPN answers for some weeks and not others in the same request.

    This is the expected shape of the real failure, not an exotic one: the
    403s are edge rate-limiting, and /sync asks for up to eight weeks in a
    row, so the later asks are the ones that get refused.
    """
    import elogim.espn as espn

    def flaky(season, week, season_type=2, timeout=15):
        # The live week comes back; the weeks asked for after it are refused.
        # Keyed on the week rather than call order so it behaves the same on
        # every request, not just the first.
        if week > 3:
            raise espn.EspnUnavailable("403 from the edge")
        return []

    monkeypatch.setattr(espn, "get_current_nfl_week", lambda timeout=10: (2026, 3, 2))
    monkeypatch.setattr(espn, "fetch_week", flaky)


def test_a_partial_failure_still_records_that_data_arrived(db, app_module, espn_flaky):
    """If any week came back, ESPN is reachable and our data is current as of
    now. Letting last_espn_ok go stale here makes the freshness alarm fire
    while data is flowing -- a false alarm in exactly the steady state the
    rate-limiting produces."""
    app_module.app.test_client().get(f"/sync?token={TOKEN}")
    assert get_setting(db, app_module.ESPN_OK_KEY), (
        "a sync that fetched a week recorded no freshness"
    )


def test_a_partial_failure_does_not_climb_the_blackout_counter(
    db, app_module, espn_flaky
):
    """consecutive_espn_failures means consecutive syncs that got *nothing*.
    If a partial run counts, three of them trip the alarm while the board is
    up to date."""
    c = app_module.app.test_client()
    for _ in range(3):
        c.get(f"/sync?token={TOKEN}")
    assert int(get_setting(db, app_module.ESPN_FAIL_COUNT_KEY)) == 0


def test_a_partial_failure_is_still_visible(db, app_module, espn_flaky):
    """Not alarming is not the same as hiding it."""
    c = app_module.app.test_client()
    body = c.get(f"/sync?token={TOKEN}").get_json()
    assert body["espn_unavailable"] >= 1

    probe = c.get(f"/sync/freshness?token={TOKEN}").get_json()
    assert probe["last_espn_failure"], "a partial failure left no trace at all"


def test_the_probe_survives_a_timestamp_stored_without_a_timezone(
    db, app_module
):
    """The probe is what the alarm reads, so it has to answer even when the
    stored value is wrong. A naive timestamp raises TypeError on subtraction,
    not ValueError."""
    set_setting(db, app_module.ESPN_OK_KEY, "2026-09-16T00:00:00")  # no offset
    db.commit()

    resp = app_module.app.test_client().get(f"/sync/freshness?token={TOKEN}")
    assert resp.status_code == 200
    assert resp.get_json()["last_espn_ok_age_seconds"] is None


def test_the_probe_survives_an_unparseable_timestamp(db, app_module):
    set_setting(db, app_module.ESPN_OK_KEY, "not a date")
    db.commit()

    resp = app_module.app.test_client().get(f"/sync/freshness?token={TOKEN}")
    assert resp.status_code == 200
    assert resp.get_json()["last_espn_ok_age_seconds"] is None
