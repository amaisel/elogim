"""Decide whether the app has gone quiet in a way worth an email.

Driven by .github/workflows/espn-freshness.yml, which owns the schedule and
the secret; everything that needs judgement lives here, where tests can reach
it (tests/test_espn_freshness_alarm.py).

The problem it exists for: `/sync` answers 200 when it cannot reach ESPN, on
purpose -- a 5xx would count towards cron-job.org's 25-consecutive-failure
auto-disable, so a long ESPN outage would switch the sync window off and
leave it off. See DEPLOY.md > The failure that answers 200. So there is no
failing status code for cron-job.org to see, and something has to read the
body instead.

The hard part is not the reading. It is staying quiet during the ~37 hours a
week the instance is asleep by design, without also going blind. An alarm
that emails three times a week for a sleep window stops being read, which
costs more than having no alarm at all.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

# The daytime gaps from DEPLOY.md > When it needs to run, as UTC hours:
# weekday (Mon = 0) -> [asleep from, awake again at). Four days a week are
# covered end to end and do not appear here.
#
# Duplicated from DEPLOY.md and from the cron-job.org schedule rather than
# derived, because the one thing this must not do is ask the app -- see
# should_not_ask. Change the windows there and change them here; there is a
# test that states the table so the diff is visible.
SLEEP_GAPS = {
    0: (6, 15),  # Mon 06:00-14:59 -- opens early, MNF is behind it
    1: (6, 19),  # Tue 06:00-18:59
    2: (4, 19),  # Wed 04:00-18:59
}

# How long after a window opens before its freshness is anyone's business.
# The instance has just been woken and the warm-up pings run every 10
# minutes, so asking immediately reads the sleep gap itself as staleness.
# An hour is several pings' worth of margin, and costs nothing: the gaps sit
# inside 02:00-14:00 Eastern, when the league never plays.
DEFAULT_WARMUP_MINUTES = 60

# Hours without a good ESPN fetch, *inside an awake window*, before this is
# worth an email. The windows ping /sync every 5-10 minutes, so six hours of
# silence is not a slow patch, it is a dead sync.
DEFAULT_STALE_HOURS = 6.0

# Consecutive syncs that reached nothing at all before this is worth an
# email. At the 5-minute live cadence six is half an hour of total blackout;
# at the 10-minute warm-up cadence, an hour. Three -- the first cut -- was
# fifteen minutes, which is a blip, and blips are what teach you to filter
# the alert into a folder you never open.
DEFAULT_FAIL_STREAK = 6


def is_asleep(when: datetime) -> bool:
    """Is the instance inside one of its scheduled sleep gaps?"""
    gap = SLEEP_GAPS.get(when.weekday())
    return bool(gap) and gap[0] <= when.hour < gap[1]


def should_not_ask(now: datetime, warmup_minutes: int = DEFAULT_WARMUP_MINUTES) -> bool:
    """True when asking the app would be worse than not knowing.

    Two states, one rule, because the fix for the first creates the second.

    The instance is hibernated for most of Monday to Wednesday daytime.
    Render's router does not turn away a request for a sleeping instance --
    it *wakes* it and holds the connection. So a probe during a gap does not
    see a 503 to be quiet about: it boots the instance, reads a last_espn_ok
    that is hours old precisely because the instance had been asleep, and
    emails about the sleep it just interrupted. It also burns the instance
    hours the gaps exist to save -- roughly 40 a month against ~177 of
    headroom, since each wake costs Render's 15-minute hibernate timer.

    Walking back minute by minute covers the second state for free: for the
    first hour after a window opens, some recent minute was still asleep, so
    the same check holds fire while the warm-up pings catch us up.

    The 503 handling in main() stays as the backstop for the case this
    cannot see -- Render spinning the instance down early, or a window that
    is not where this table says it is.
    """
    return any(is_asleep(now - timedelta(minutes=m)) for m in range(warmup_minutes + 1))


def problems(data: dict, stale_seconds: float, fail_streak: int) -> list[str]:
    """What, if anything, is wrong with this freshness report."""
    age = data.get("last_espn_ok_age_seconds")
    fails = data.get("consecutive_espn_failures") or 0
    upcoming = data.get("upcoming_games") or 0

    found = []
    if fails >= fail_streak:
        found.append(f"{fails} consecutive syncs reached ESPN and got nothing")
    # Gated on upcoming games throughout: hours stale with every game already
    # final is June, not an outage, and there is nothing to be current about.
    if upcoming and age is not None and age > stale_seconds:
        found.append(
            f"no good ESPN fetch for {age / 3600:.1f} h "
            f"with {upcoming} game(s) still to settle"
        )
    if upcoming and age is None:
        found.append(f"never fetched from ESPN, {upcoming} game(s) outstanding")
    return found


def describe(data: dict) -> str:
    """The report itself, which is worth having in the run summary even when
    nothing is wrong -- it is the only place this state is visible."""
    age = data.get("last_espn_ok_age_seconds")
    lines = [
        "| | |",
        "|---|---|",
        f"| Season / week | {data.get('season')} / {data.get('week')} |",
        f"| Last good ESPN fetch | {data.get('last_espn_ok') or 'never'} |",
        f"| Age | {'n/a' if age is None else f'{age / 3600:.1f} h'} |",
        f"| Consecutive failures | {data.get('consecutive_espn_failures') or 0} |",
        f"| Games not yet final | {data.get('upcoming_games') or 0} |",
    ]
    if data.get("last_espn_failure"):
        lines.append(f"\nLast failure: `{data['last_espn_failure']}`")
    return "\n".join(lines)


class BouncedToLogin(RuntimeError):
    """The probe did not reach /sync/freshness as an authorised caller."""


def fetch(base: str, token: str, timeout: int = 45) -> dict:
    req = urllib.request.Request(
        f"{base}/sync/freshness",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode()
        # Neither failure below is an HTTP error: before_request bounces the
        # request to /login, urlopen follows the redirect, and the answer is
        # a page of HTML. Left alone it arrives as `JSONDecodeError:
        # Expecting value`, which is not a useful thing to be emailed at
        # 04:23.
        #
        # Two causes, and they are indistinguishable from out here, because
        # before_request runs before routing -- an unknown path redirects to
        # /login rather than answering 404. Measured against production while
        # this endpoint was still unmerged: GET /sync/freshness and GET
        # /definitely-not-a-route both answer 302 -> /login. So the message
        # names both rather than guessing.
        if r.url.rstrip("/").endswith("/login"):
            raise BouncedToLogin(
                "the app redirected to /login. Either ELOGIM_SYNC_TOKEN does "
                "not match the app's, or /sync/freshness is not deployed yet "
                "-- an unknown path redirects rather than answering 404."
            )
        return json.loads(body)


def main(now: datetime | None = None, out=sys.stdout) -> int:
    def say(text):
        print(text, file=out)

    token = os.environ.get("SYNC_TOKEN") or ""
    if not token:
        # Fail, rather than exiting 0 with a warning as cron-watchdog.yml
        # does. An unconfigured watchdog is a missing safety net; an
        # unconfigured *alarm* is worse than none, because you believe you
        # are covered. Failing is what gets an email out, and "the alarm is
        # not wired up" is exactly the kind of thing worth one.
        say("## Not configured\n")
        say(
            "Set the repository secret `ELOGIM_SYNC_TOKEN` to the same value as the\n"
            "app's env var. Until then nothing is checking whether syncs are\n"
            "silently doing nothing."
        )
        return 1

    base = (os.environ.get("BASE") or "").rstrip("/")
    if not base:
        say("## Not configured\n")
        say("Set the repository variable `ELOGIM_BASE_URL` to the app's address.")
        return 1
    stale = float(os.environ.get("STALE_HOURS") or DEFAULT_STALE_HOURS) * 3600
    streak = int(os.environ.get("FAIL_STREAK") or DEFAULT_FAIL_STREAK)
    warmup = int(os.environ.get("WARMUP_MINUTES") or DEFAULT_WARMUP_MINUTES)

    now = now or datetime.now(timezone.utc)
    if should_not_ask(now, warmup):
        say(f"Inside a scheduled sleep window, or within {warmup} min of one ending.")
        say("\nNot asking: the probe would wake the instance and then complain")
        say("about the sleep it interrupted. See DEPLOY.md > When it needs to run.")
        return 0

    try:
        data = fetch(base, token)
    except urllib.error.HTTPError as e:
        routing = e.headers.get("x-render-routing", "") if e.headers else ""
        if e.code == 503 and "hibernate" in routing:
            # Down rather than asleep-by-schedule: Render spun it down early,
            # or is failing to wake it. Neither is a data problem and both
            # are already covered -- a wake outage produces failing cron
            # pings, which email on their own. Staying quiet here is what
            # keeps this alert worth reading.
            say(f"Instance is not up (503, x-render-routing: {routing}).")
            say("\nNot an alert -- see DEPLOY.md > Why the windows open early.")
            return 0
        say(f"## Could not read freshness\n\nHTTP {e.code} from {base}/sync/freshness")
        say(f"\n`x-render-routing: {routing or '(none)'}`")
        return 1
    except Exception as exc:  # noqa: BLE001
        say(f"## Could not read freshness\n\n`{type(exc).__name__}: {exc}`")
        return 1

    say(describe(data))

    found = problems(data, stale, streak)
    if not found:
        say("\nFresh enough -- nothing to report.")
        return 0

    say("\n## Stale\n")
    for p in found:
        say(f"- {p}")
    say(
        "\n`/sync` answers 200 in this state on purpose, so nothing else will "
        "tell you. Check the app logs for `elogim.espn` warnings; if they are "
        "403s from ESPN's edge, do **not** reach for a browser User-Agent -- "
        "see the measured table in `elogim/espn.py`."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
