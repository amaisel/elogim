"""A game being played has to look like one.

Live scores were already arriving and being stored -- sync_scores has always
written the score of a game in progress, not just a final one. The card simply
never read them: it asked `completed` before showing a score, so a game at
27-17 in the third quarter rendered "@" while the real numbers sat in the same
database row the template was looping over.

These tests cover the two halves of fixing that: the clock and situation ESPN
sends alongside the score (extracted, stored, cleared when the game ends, and
ignored once stale), and the poller cadence that keeps them worth showing.
"""

import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import elogim.data as data
from elogim.data import (
    LIVE_STALE_AFTER,
    add_game,
    create_player,
    get_db,
    get_live_states,
    get_week_games,
    init_db,
    record_live_state,
)
from elogim.espn import _live_state

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["game_live", "picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]

TEMPLATE = Path(__file__).resolve().parent.parent / "elogim" / "templates" / "index.html"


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


# --------------------------------------------------------------------------
# Reading the payload
# --------------------------------------------------------------------------

def _event(state="in", situation=True, possession="2", period=3, red_zone=False):
    """An ESPN scoreboard event, shaped like the live one this was built from.

    The values are from a real in-progress response (DET at BUF, 2026 week 2,
    3:28 left in the third), trimmed to the keys _live_state reads.
    """
    comp = {
        "competitors": [
            {"id": "2", "homeAway": "home", "team": {"abbreviation": "BUF"}, "score": "27"},
            {"id": "8", "homeAway": "away", "team": {"abbreviation": "DET"}, "score": "17"},
        ],
    }
    if situation:
        comp["situation"] = {
            "down": 2,
            "distance": 10,
            "downDistanceText": "2nd & 10 at DET 40",
            "isRedZone": red_zone,
            "possession": possession,
        }
    detail = {"in": "3:28 - 3rd", "pre": "Thu, September 18th", "post": "Final"}[state]
    name = {
        "in": "STATUS_IN_PROGRESS",
        "pre": "STATUS_SCHEDULED",
        "post": "STATUS_FINAL",
    }[state]
    event = {
        "id": "401872932",
        "date": "2026-09-19T00:15Z",
        "status": {
            "clock": 208.0,
            "displayClock": "3:28",
            "period": period,
            "type": {"name": name, "state": state, "shortDetail": detail},
        },
        "competitions": [comp],
    }
    return event, comp


def test_live_state_reads_the_clock_and_the_situation():
    event, comp = _event()
    live = _live_state(event, comp)

    assert live["period"] == 3
    assert live["clock"] == 208.0
    assert live["display_clock"] == "3:28"
    assert live["detail"] == "3:28 - 3rd"
    assert live["down_distance"] == "2nd & 10 at DET 40"
    assert live["is_red_zone"] is False


def test_possession_is_resolved_from_a_team_id():
    """ESPN names the team with the ball by ID, not abbreviation. Resolving it
    against the event's own competitors is what saves us from keeping a copy of
    their ID table in sync with theirs."""
    event, comp = _event(possession="8")
    assert _live_state(event, comp)["possession"] == "DET"

    event, comp = _event(possession="2")
    assert _live_state(event, comp)["possession"] == "BUF"


def test_possession_takes_our_spelling_of_washington():
    """ESPN says WSH and we say WAS everywhere else; the possession chip must
    not be the one place a 33rd team appears."""
    event, comp = _event(possession="52")
    comp["competitors"].append(
        {"id": "52", "homeAway": "away", "team": {"abbreviation": "WSH"}, "score": "3"}
    )
    assert _live_state(event, comp)["possession"] == "WAS"


def test_an_unknown_possession_id_costs_one_chip_not_the_strip():
    event, comp = _event(possession="9999")
    live = _live_state(event, comp)
    assert live is not None
    assert live["possession"] is None
    assert live["down_distance"] == "2nd & 10 at DET 40"


@pytest.mark.parametrize("state", ["pre", "post"])
def test_only_a_game_in_progress_has_live_state(state):
    """A scheduled game has nothing to say and a finished one says it with its
    score. The None is what clears the stored row -- see record_live_state."""
    event, comp = _event(state=state)
    assert _live_state(event, comp) is None


def test_halftime_still_reports_even_with_no_situation():
    """ESPN drops `situation` at halftime, before the first snap, and on any
    game it has no play-by-play for. The clock has to survive that."""
    event, comp = _event(situation=False)
    event["status"]["type"]["shortDetail"] = "Halftime"
    live = _live_state(event, comp)

    assert live["detail"] == "Halftime"
    assert live["down_distance"] is None
    assert live["possession"] is None
    assert live["is_red_zone"] is False


def test_a_payload_missing_status_entirely_is_not_live():
    """Everything here is read defensively: the endpoint is undocumented and
    may drop a key without notice. Nothing in this path may raise."""
    assert _live_state({}, {}) is None


def test_fetch_week_carries_live_state_through(monkeypatch):
    """The whole point of the extractor: sync gets the live detail handed to it
    alongside the score, in the same response it already made."""
    import elogim.espn as espn

    event, _ = _event()
    monkeypatch.setattr(espn, "_fetch_with_retry", lambda params, timeout=15: {"events": [event]})

    games = espn.fetch_week(2026, 2)
    assert len(games) == 1
    assert games[0]["live"]["detail"] == "3:28 - 3rd"
    assert games[0]["live"]["possession"] == "BUF"


# --------------------------------------------------------------------------
# Storing it
# --------------------------------------------------------------------------

def _live_game(db, *, week=2, score=(17, 27), kickoff=None):
    """A game in progress: past kickoff, scored, not complete."""
    game_id = add_game(db, 2026, week, "BUF", "DET")
    if kickoff is None:
        kickoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    db.execute(
        "UPDATE games SET away_score = ?, home_score = ?, kickoff = ? WHERE id = ?",
        (score[0], score[1], kickoff, game_id),
    )
    db.commit()
    return game_id


def test_record_live_state_stores_and_then_clears(db):
    game_id = _live_game(db)
    event, comp = _event()

    record_live_state(db, game_id, _live_state(event, comp))
    db.commit()
    assert get_live_states(db, 2026, 2)[game_id]["down_distance"] == "2nd & 10 at DET 40"

    # The game ends: _live_state returns None, and the row has to go with it,
    # or the card wears the clock it stopped at for the rest of the season.
    record_live_state(db, game_id, None)
    db.commit()
    assert get_live_states(db, 2026, 2) == {}


def test_recording_twice_updates_rather_than_failing(db):
    """Every poll of every live game runs through here, so the second write of
    the same game is the normal case, not an error."""
    game_id = _live_game(db)
    event, comp = _event()
    record_live_state(db, game_id, _live_state(event, comp))
    db.commit()

    event2, comp2 = _event(period=4, red_zone=True)
    event2["status"]["type"]["shortDetail"] = "0:41 - 4th"
    comp2["situation"]["downDistanceText"] = "3rd & 2 at BUF 8"
    record_live_state(db, game_id, _live_state(event2, comp2))
    db.commit()

    state = get_live_states(db, 2026, 2)[game_id]
    assert state["detail"] == "0:41 - 4th"
    assert state["down_distance"] == "3rd & 2 at BUF 8"
    assert state["is_red_zone"] is True
    assert db.execute("SELECT COUNT(*) AS c FROM game_live").fetchone()["c"] == 1


def test_a_stale_row_is_not_shown(db):
    """A ten-minute-old "2nd & 10" is worse than none: it looks current. The
    score survives -- that lives on `games` and is simply the last one known."""
    game_id = _live_game(db)
    event, comp = _event()
    record_live_state(db, game_id, _live_state(event, comp))
    stale = datetime.now(timezone.utc) - LIVE_STALE_AFTER - timedelta(minutes=1)
    db.execute("UPDATE game_live SET updated_at = ? WHERE game_id = ?", (stale.isoformat(), game_id))
    db.commit()

    assert get_live_states(db, 2026, 2) == {}
    assert get_week_games(db, 2026, 2)[0]["has_score"] is True


def test_a_completed_game_never_carries_live_state(db):
    """Belt and braces for the row that should already be gone: a sync that
    died between the score write and the delete must not leave a final game
    wearing a running clock."""
    game_id = _live_game(db)
    event, comp = _event()
    record_live_state(db, game_id, _live_state(event, comp))
    db.execute("UPDATE games SET completed = 1 WHERE id = ?", (game_id,))
    db.commit()

    assert get_live_states(db, 2026, 2) == {}
    assert get_week_games(db, 2026, 2)[0]["live"] is None


def test_sync_scores_clears_the_clock_on_the_poll_that_marks_it_final(db, monkeypatch):
    """The transition is the moment that matters, and it is one sync: the same
    call writes the final score and takes the clock off."""
    import elogim.espn as espn

    game_id = _live_game(db)
    db.execute("UPDATE games SET espn_id = ? WHERE id = ?", ("401872932", game_id))
    db.commit()

    in_progress, comp = _event()
    record_live_state(db, game_id, _live_state(in_progress, comp))
    db.commit()
    assert get_live_states(db, 2026, 2)

    def final_week(season, week, season_type=2, timeout=15):
        event, comp = _event(state="post")
        return [{
            "espn_id": "401872932",
            "home_team": "BUF", "away_team": "DET",
            "home_score": 30, "away_score": 20,
            "kickoff": "2026-09-19T00:15Z", "status": "STATUS_FINAL",
            "neutral": False, "season_type": 2,
            "live": _live_state(event, comp),
        }]

    monkeypatch.setattr(espn, "fetch_week", final_week)
    assert espn.sync_scores(db, 2026, 2) == 1

    assert get_live_states(db, 2026, 2) == {}
    game = get_week_games(db, 2026, 2)[0]
    assert game["completed"] == 1
    assert game["live"] is None


def test_sync_week_records_live_state_for_a_game_it_has_just_inserted(db, monkeypatch):
    """A week pulled for the first time mid-slate has to come back with the
    clock too, not only on the poll after it."""
    import elogim.espn as espn

    event, comp = _event()

    def one_live_game(season, week, season_type=2, timeout=15):
        return [{
            "espn_id": "401872932",
            "home_team": "BUF", "away_team": "DET",
            "home_score": 27, "away_score": 17,
            "kickoff": "2026-09-19T00:15Z", "status": "STATUS_IN_PROGRESS",
            "neutral": False, "season_type": 2,
            "live": _live_state(event, comp),
        }]

    monkeypatch.setattr(espn, "fetch_week", one_live_game)
    espn.sync_week(db, 2026, 2)

    game = get_week_games(db, 2026, 2)[0]
    assert game["live"]["detail"] == "3:28 - 3rd"
    assert game["live"]["possession"] == "BUF"


def test_a_sync_stub_without_live_state_still_works(db, monkeypatch):
    """Most of the suite stubs fetch_week with dicts that predate this feature,
    and so does any caller written against the older shape. A missing key means
    no live state, not a KeyError."""
    import elogim.espn as espn

    def no_live_key(season, week, season_type=2, timeout=15):
        return [{
            "espn_id": "401872932",
            "home_team": "BUF", "away_team": "DET",
            "home_score": None, "away_score": None,
            "kickoff": "2026-09-19T00:15Z", "status": "STATUS_SCHEDULED",
            "neutral": False, "season_type": 2,
        }]

    monkeypatch.setattr(espn, "fetch_week", no_live_key)
    espn.sync_week(db, 2026, 2)
    assert get_week_games(db, 2026, 2)[0]["live"] is None


# --------------------------------------------------------------------------
# Showing it
# --------------------------------------------------------------------------

def test_a_game_in_progress_has_a_score_to_show(db):
    """The bug in one assertion: `completed` was the wrong question."""
    _live_game(db)
    game = get_week_games(db, 2026, 2)[0]

    assert game["completed"] == 0
    assert game["has_score"] is True


def test_a_game_that_has_not_kicked_off_has_nothing_to_show(db):
    game_id = add_game(db, 2026, 2, "BUF", "DET")
    db.execute(
        "UPDATE games SET kickoff = ? WHERE id = ?",
        ((datetime.now(timezone.utc) + timedelta(days=1)).isoformat(), game_id),
    )
    db.commit()

    game = get_week_games(db, 2026, 2)[0]
    assert game["has_score"] is False
    assert game["live"] is None


def test_the_card_asks_has_score_rather_than_completed():
    """Pinned in the template itself: the centre column must not go back to
    gating the score on the game being over."""
    source = TEMPLATE.read_text()
    assert "{% if game.has_score %}" in source
    assert "{% if game.completed and game.away_score is not none %}" not in source


def test_the_page_shows_the_live_score_and_says_it_is_live(db):
    """End to end, through the template that renders it."""
    from elogim.app import app

    game_id = _live_game(db, score=(17, 27))
    event, comp = _event()
    record_live_state(db, game_id, _live_state(event, comp))
    db.commit()

    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as s:
        s["user_id"] = create_player(db, "alex", "1234")["id"]

    html = client.get("/week/2").get_data(as_text=True)

    assert "17 - 27" in html, "the live score never reached the card"
    assert "LIVE" in html
    assert "3:28 - 3rd" in html
    assert "2nd &amp; 10 at DET 40" in html
    # A game in progress is locked, but that is not the news about it.
    assert not re.search(r"LOCKED", html), "a live game should say LIVE, not LOCKED"


def test_a_live_game_is_not_given_a_winner(db):
    """Leading is not winning. The winner/loser styling stays on `completed`."""
    from elogim.app import app

    _live_game(db, score=(3, 31))
    app.config["TESTING"] = True
    client = app.test_client()
    with client.session_transaction() as s:
        s["user_id"] = create_player(db, "alex", "1234")["id"]

    html = client.get("/week/2").get_data(as_text=True)
    assert not re.search(r'class="team-side[^"]*\bwinner\b', html)
    assert not re.search(r'class="team-side[^"]*\bloser\b', html)


# --------------------------------------------------------------------------
# The cadence
# --------------------------------------------------------------------------

class _KeepOpen:
    """A connection poll_scores may "close" without ending the test's.

    poll_scores owns its connection and closes it in a finally block, which is
    right in production and awkward here -- and sqlite3.Connection.close cannot
    be monkeypatched, being read-only.
    """

    def __init__(self, conn):
        self._conn = conn

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    def commit(self):
        self._conn.commit()

    def close(self):
        pass


def test_the_poller_speeds_up_while_a_game_is_being_played(db):
    from elogim.tasks import (
        IDLE_POLL_SECONDS,
        LIVE_POLL_SECONDS,
        poll_interval_seconds,
        weeks_in_progress,
    )

    now = datetime(2026, 9, 21, 18, 30, tzinfo=timezone.utc)
    _live_game(db, kickoff=(now - timedelta(minutes=40)).isoformat())

    assert weeks_in_progress(db, now) == [(2026, 2)]
    assert poll_interval_seconds(db, now) == LIVE_POLL_SECONDS
    # An hour before kickoff there is nothing to watch.
    assert poll_interval_seconds(db, now - timedelta(hours=2)) == IDLE_POLL_SECONDS


def test_a_game_left_unfinished_does_not_pin_the_poller_forever(db):
    """A sync that never came back leaves a game not-final. Without a bound on
    the window that would be one ESPN request a minute for the rest of the
    season."""
    from elogim.tasks import GAME_WINDOW, IDLE_POLL_SECONDS, poll_interval_seconds

    now = datetime(2026, 9, 21, 18, 30, tzinfo=timezone.utc)
    _live_game(db, kickoff=(now - GAME_WINDOW - timedelta(minutes=1)).isoformat())

    assert poll_interval_seconds(db, now) == IDLE_POLL_SECONDS


def test_a_finished_game_is_not_in_progress(db):
    from elogim.tasks import IDLE_POLL_SECONDS, poll_interval_seconds

    now = datetime(2026, 9, 21, 18, 30, tzinfo=timezone.utc)
    game_id = _live_game(db, kickoff=(now - timedelta(minutes=40)).isoformat())
    db.execute("UPDATE games SET completed = 1 WHERE id = ?", (game_id,))
    db.commit()

    assert poll_interval_seconds(db, now) == IDLE_POLL_SECONDS


def test_a_game_with_no_kickoff_is_never_in_progress(db):
    """Manually added games have no kickoff at all."""
    from elogim.tasks import IDLE_POLL_SECONDS, poll_interval_seconds

    add_game(db, 2026, 2, "BUF", "DET")
    db.commit()
    assert poll_interval_seconds(db) == IDLE_POLL_SECONDS


def test_the_minute_cadence_does_not_ask_espn_what_week_it_is(db, monkeypatch):
    """The promise that makes a minute affordable: one request per live week and
    nothing else. Asking for the current week, and re-pulling the next two
    schedules, are worth a request every five minutes and not every one -- the
    week does not change mid-slate and neither does next week's schedule."""
    import elogim.espn as espn
    import elogim.tasks as tasks

    _live_game(db, kickoff=(datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat())

    def unexpected(*a, **k):
        raise AssertionError("the live path must not ask ESPN for the current week")

    monkeypatch.setattr(espn, "get_current_nfl_week", unexpected)
    monkeypatch.setattr("elogim.app._sync_upcoming_weeks", unexpected)

    synced = []
    monkeypatch.setattr(espn, "sync_scores", lambda db_, s, w: synced.append((s, w)) or 0)
    monkeypatch.setattr(tasks, "get_db", lambda: _KeepOpen(db))

    tasks.poll_scores()

    assert synced == [(2026, 2)], "the live week was not polled"


def test_the_slow_poll_still_pulls_the_upcoming_weeks(db, monkeypatch):
    """Nothing about the fast path may cost the between-games behaviour: with
    no game on the clock this is the poll that keeps future slates pickable."""
    import elogim.espn as espn
    import elogim.tasks as tasks

    monkeypatch.setattr(espn, "get_current_nfl_week", lambda timeout=10: (2026, 2, 2))
    monkeypatch.setattr(espn, "sync_scores", lambda db_, s, w: 0)

    ahead = []
    monkeypatch.setattr("elogim.app._sync_upcoming_weeks", lambda db_, s, w: ahead.append((s, w)))
    monkeypatch.setattr(tasks, "get_db", lambda: _KeepOpen(db))

    tasks.poll_scores()

    assert ahead == [(2026, 2)]


def test_a_poll_that_reached_nothing_does_not_claim_a_sync(db, monkeypatch):
    """`last_score_sync` is the stampede guard _sync_if_stale reads before
    syncing on a page load. Stamping it after a poll that got nothing out of
    ESPN would suppress the retry that exists for exactly that case -- which is
    the same mistake, in a different place, as a sync that reached nothing
    reporting success."""
    import elogim.espn as espn
    import elogim.tasks as tasks
    from elogim.data import get_setting

    _live_game(db, kickoff=(datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat())

    def unreachable(*a, **k):
        raise espn.EspnUnavailable("ESPN is having a moment")

    monkeypatch.setattr(espn, "sync_scores", unreachable)
    monkeypatch.setattr(tasks, "get_db", lambda: _KeepOpen(db))

    tasks.poll_scores()

    assert get_setting(db, "last_score_sync") is None


def test_a_poll_that_worked_does_record_one(db, monkeypatch):
    import elogim.espn as espn
    import elogim.tasks as tasks
    from elogim.data import get_setting

    _live_game(db, kickoff=(datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat())
    monkeypatch.setattr(espn, "sync_scores", lambda db_, s, w: 0)
    monkeypatch.setattr(tasks, "get_db", lambda: _KeepOpen(db))

    tasks.poll_scores()

    assert get_setting(db, "last_score_sync") is not None


# --------------------------------------------------------------------------
# The scoreless game we have lost touch with
# --------------------------------------------------------------------------
#
# A stale row drops the clock and leaves the score, which is right for 27-17:
# it is the last score we know about, and the card says so by showing no
# clock. At 0-0 that reasoning runs out. Every game is 0-0 for its first
# drive, so a scoreless game with no clock and no final is indistinguishable
# from one that has not kicked off -- and showing it as a score claims we
# watched a scoreless game rather than that we stopped watching one.
#
# This is not hypothetical: two games on the live week-2 slate this was built
# against sat at 0-0 into the second quarter, and the poller only has to go
# quiet for LIVE_STALE_AFTER for one of them to land here.


def _stale_row(db, game_id, live):
    """Store live state and then age it past LIVE_STALE_AFTER."""
    record_live_state(db, game_id, live)
    db.execute(
        "UPDATE game_live SET updated_at = ? WHERE game_id = ?",
        ((datetime.now(timezone.utc) - LIVE_STALE_AFTER - timedelta(minutes=1)).isoformat(), game_id),
    )
    db.commit()


def test_a_scoreless_game_with_no_clock_shows_nothing(db):
    """0-0 and out of touch: the card cannot tell this from a game that has
    not started, so it says the same thing."""
    game_id = _live_game(db, score=(0, 0))
    event, comp = _event()
    _stale_row(db, game_id, _live_state(event, comp))

    game = get_week_games(db, 2026, 2)[0]
    assert game["live"] is None, "the row should have aged out"
    assert game["has_score"] is False
    assert game["away_score"] == 0, "the row keeps the score; only the card declines it"


def test_a_scoreless_game_being_played_still_shows_its_score(db):
    """0-0 with a clock is the first drive of every game, and the LIVE flag
    plus the clock are what make it legible."""
    game_id = _live_game(db, score=(0, 0))
    record_live_state(db, game_id, _live_state(*_event()))
    db.commit()

    game = get_week_games(db, 2026, 2)[0]
    assert game["live"] is not None
    assert game["has_score"] is True


def test_a_stale_game_that_scored_keeps_the_last_score_we_know(db):
    """The asymmetry is the point: only 0-0 is ambiguous. 27-17 with no clock
    still says something true."""
    game_id = _live_game(db, score=(17, 27))
    event, comp = _event()
    _stale_row(db, game_id, _live_state(event, comp))

    game = get_week_games(db, 2026, 2)[0]
    assert game["live"] is None
    assert game["has_score"] is True


def test_a_scoreless_final_is_still_a_result(db):
    """A 0-0 final is a real if vanishingly rare outcome, and `completed`
    settles it -- we are not out of touch, the game simply ended that way."""
    game_id = _live_game(db, score=(0, 0))
    db.execute("UPDATE games SET completed = 1 WHERE id = ?", (game_id,))
    db.commit()

    game = get_week_games(db, 2026, 2)[0]
    assert game["has_score"] is True


def test_the_card_for_a_scoreless_stale_game_renders_no_score(db):
    """End to end: this has to reach the template, because the whole failure
    is visual -- a bare "0 - 0" with no LIVE flag reads as a played result."""
    from elogim.app import app

    game_id = _live_game(db, score=(0, 0))
    event, comp = _event()
    _stale_row(db, game_id, _live_state(event, comp))
    create_player(db, "Tester", "1234")
    db.commit()

    app.config["TESTING"] = True
    client = app.test_client()
    client.post("/login", data={"username": "Tester", "code": "1234"}, follow_redirects=True)
    html = client.get("/week/2").get_data(as_text=True)

    assert "<div>@</div>" in html
    assert "0 - 0" not in html
    assert "live-flag" not in html
