"""The alarm that reads the body /sync answers 200 with.

The decision it makes is the whole point of scripts/espn_freshness.py -- an
alarm that fires during the ~37 hours a week the instance is asleep by design
emails three times a week for nothing, and an alert nobody reads is worse
than no alert, because you believe you are covered.

That was the shape of the first version's bug, and the reason this file
exists: the sleep guard caught a `hibernate` 503, but Render's router does
not turn away a request for a sleeping instance -- it wakes it and holds the
connection. So in the healthy case the probe never saw a 503. It booted the
instance, read a last_espn_ok that was hours old *because* the instance had
been asleep, and emailed about the sleep it had just interrupted. The guard
only worked when things were already broken.
"""

import importlib.util
import io
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "espn_freshness_alarm",
    Path(__file__).resolve().parent.parent / "scripts" / "espn_freshness.py",
)
alarm = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(alarm)

TOKEN = "s3cret-token"


def utc(day, hour, minute=23):
    """A September 2026 datetime. 14th is a Monday, so day % 7 == 0 is Monday."""
    return datetime(2026, 9, day, hour, minute, tzinfo=timezone.utc)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("SYNC_TOKEN", TOKEN)
    monkeypatch.setenv("BASE", "https://example.invalid")
    for var in ("STALE_HOURS", "FAIL_STREAK", "WARMUP_MINUTES"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def answers(monkeypatch):
    """Stub the probe and record whether it was called at all."""
    calls = []

    def _answer(payload=None, raising=None):
        def _fetch(base, token, timeout=45):
            calls.append((base, token))
            if raising is not None:
                raise raising
            return payload

        monkeypatch.setattr(alarm, "fetch", _fetch)
        return calls

    _answer.calls = calls
    return _answer


def run(now, out=None):
    out = out if out is not None else io.StringIO()
    return alarm.main(now=now, out=out), out.getvalue()


def fresh(**overrides):
    body = {
        "season": 2026,
        "week": 3,
        "last_espn_ok": "2026-09-20T12:00:00+00:00",
        "last_espn_ok_age_seconds": 600,
        "last_espn_failure": None,
        "consecutive_espn_failures": 0,
        "upcoming_games": 4,
    }
    body.update(overrides)
    return body


# --- the sleep windows, which are the reason this is a script ---

def test_the_sleep_table_is_the_one_in_deploy_md():
    """Stated rather than derived, so changing DEPLOY.md's window table and
    not this shows up as a failing test rather than as a false alarm three
    mornings a week."""
    assert alarm.SLEEP_GAPS == {0: (6, 15), 1: (6, 19), 2: (4, 19)}

    assert alarm.is_asleep(utc(14, 10)), "Mon 10:00 is inside the 06:00-14:59 gap"
    assert not alarm.is_asleep(utc(14, 15)), "Mon 15:00 is when the window opens"
    assert alarm.is_asleep(utc(15, 18)), "Tue 18:00 is inside the 06:00-18:59 gap"
    assert alarm.is_asleep(utc(16, 4)), "Wed sleeps from 04:00, an hour before the others"
    assert not alarm.is_asleep(utc(16, 3)), "Wed 03:00 is still awake"
    for day in (17, 18, 19, 20):  # Thu, Fri, Sat, Sun
        assert not alarm.is_asleep(utc(day, 12)), "Thu-Sun are covered end to end"


def test_it_does_not_ask_during_a_sleep_window(env, answers):
    """The finding this file was written for.

    A Tuesday noon run would wake the instance, read a last_espn_ok ~6.4 h
    old -- the gap itself -- and email. Against DEPLOY.md's own table the
    gaps are 9, 13 and 15 hours against a 6 h threshold, so every one of the
    three would have alerted on the healthy path.
    """
    calls = answers(fresh(last_espn_ok_age_seconds=int(6.4 * 3600)))

    code, summary = run(utc(15, 12))

    assert code == 0
    assert calls == [], "the probe woke the instance it was trying not to wake"
    assert "sleep window" in summary


def test_it_holds_fire_while_the_window_is_still_warming_up(env, answers):
    """A window that opened three minutes ago has had one warm-up ping, and
    the freshness it would report is the gap that just ended."""
    calls = answers(fresh(last_espn_ok_age_seconds=13 * 3600))

    assert run(utc(15, 19, 3))[0] == 0
    assert calls == []


def test_it_asks_once_the_window_has_had_an_hour(env, answers):
    """Not blind, just patient. An hour is six warm-up pings."""
    calls = answers(fresh())

    code, summary = run(utc(15, 20, 30))

    assert code == 0
    assert len(calls) == 1
    assert "Fresh enough" in summary


def test_the_warmup_grace_is_adjustable_without_a_code_change(env, answers, monkeypatch):
    monkeypatch.setenv("WARMUP_MINUTES", "5")
    calls = answers(fresh())

    assert run(utc(15, 19, 30))[0] == 0
    assert len(calls) == 1, "a shortened grace still refused to ask"


# --- the three states that must stay quiet ---

def test_a_failed_wake_is_not_this_alarms_business(env, answers):
    """Render spinning down early or failing to wake is covered by the sync
    jobs' own failure emails. This one stays quiet so it keeps being read."""
    answers(
        raising=urllib.error.HTTPError(
            "u", 503, "Service Unavailable",
            {"x-render-routing": "hibernate-wake-error"}, None,
        )
    )

    code, summary = run(utc(20, 12))

    assert code == 0
    assert "Not an alert" in summary


def test_stale_with_every_game_final_is_june_not_an_outage(env, answers):
    answers(fresh(last_espn_ok_age_seconds=40 * 3600, upcoming_games=0))
    assert run(utc(20, 12))[0] == 0


def test_a_five_hour_outage_with_games_pending_is_inside_the_threshold(env, answers):
    """The longest wake outage on record, twice. Six hours is chosen to clear
    it without crying about it."""
    answers(fresh(last_espn_ok_age_seconds=int(5 * 3600)))
    assert run(utc(20, 12))[0] == 0


# --- the three that must not ---

def test_going_dark_during_a_slate_is_worth_an_email(env, answers):
    answers(fresh(last_espn_ok_age_seconds=int(7 * 3600)))
    code, summary = run(utc(20, 12))

    assert code == 1
    assert "still to settle" in summary


def test_a_run_of_syncs_that_reached_nothing_is_worth_an_email(env, answers):
    answers(fresh(consecutive_espn_failures=alarm.DEFAULT_FAIL_STREAK))
    code, summary = run(utc(20, 12))

    assert code == 1
    assert "reached ESPN and got nothing" in summary


def test_never_having_fetched_with_games_outstanding_is_worth_an_email(env, answers):
    answers(fresh(last_espn_ok=None, last_espn_ok_age_seconds=None))
    code, summary = run(utc(20, 12))

    assert code == 1
    assert "never fetched" in summary


# --- the streak threshold ---

def test_a_half_hour_blip_is_not_an_outage():
    """Three consecutive failures -- the first cut -- is fifteen minutes at
    the live cadence and half an hour at the warm-up one. Alerting on that
    teaches you to filter the alarm away."""
    assert alarm.problems(fresh(consecutive_espn_failures=3), 6 * 3600, alarm.DEFAULT_FAIL_STREAK) == []


def test_the_streak_threshold_is_adjustable_without_a_code_change(env, answers, monkeypatch):
    monkeypatch.setenv("FAIL_STREAK", "3")
    answers(fresh(consecutive_espn_failures=3))
    assert run(utc(20, 12))[0] == 1


def test_a_failure_streak_alerts_whether_or_not_games_are_pending():
    """Unlike the staleness rules. A run of syncs reaching nothing is broken
    machinery, and it is broken in June too."""
    found = alarm.problems(fresh(consecutive_espn_failures=9, upcoming_games=0), 6 * 3600, 6)
    assert len(found) == 1


# --- being unable to ask is itself the news ---

def test_an_unconfigured_alarm_fails_rather_than_skipping(env, answers, monkeypatch):
    """Unlike cron-watchdog.yml, which exits 0. A missing safety net is one
    thing; an alarm you believe in that is not wired up is worse than none."""
    monkeypatch.delenv("SYNC_TOKEN")
    calls = answers(fresh())

    code, summary = run(utc(20, 12))

    assert code == 1
    assert "Not configured" in summary
    assert calls == []


def test_being_bounced_to_login_says_so(env, answers):
    """Not an HTTP error -- before_request bounces to /login, urlopen follows
    the redirect, and the answer is a page of HTML. Reported as
    `JSONDecodeError: Expecting value` it is unactionable.

    Measured against production while this endpoint was still unmerged:
    /sync/freshness and /definitely-not-a-route both answer 302 -> /login,
    because before_request runs before routing. So a mismatched token and an
    undeployed endpoint look identical from here, and the message says both.
    """
    answers(raising=alarm.BouncedToLogin("redirected to /login"))
    code, summary = run(utc(20, 12))

    assert code == 1
    assert "BouncedToLogin" in summary
    assert "/login" in summary


def test_an_unreadable_probe_is_reported(env, answers):
    answers(raising=urllib.error.HTTPError("u", 500, "Boom", {}, None))
    code, summary = run(utc(20, 12))

    assert code == 1
    assert "Could not read freshness" in summary


def test_a_timeout_is_reported_rather_than_swallowed(env, answers):
    answers(raising=TimeoutError("timed out"))
    code, summary = run(utc(20, 12))

    assert code == 1
    assert "Could not read freshness" in summary


def test_the_report_is_in_the_summary_even_when_nothing_is_wrong(env, answers):
    """It is the only place this state is visible without the token."""
    answers(fresh())
    summary = run(utc(20, 12))[1]

    assert "Last good ESPN fetch" in summary
    assert "Games not yet final" in summary


def test_a_probe_that_answers_nonsense_does_not_crash_the_alarm(env, answers):
    """The endpoint reports age as null when the stored timestamp is
    unparseable, and an alarm that traceback's there is an alarm that cannot
    tell you why it is quiet."""
    answers({})
    assert run(utc(20, 12))[0] == 0


def test_a_missing_base_url_fails_and_says_which_variable(env, monkeypatch):
    monkeypatch.delenv("BASE")
    code, text = run(utc(15, 18))
    assert code == 1 and "ELOGIM_BASE_URL" in text
