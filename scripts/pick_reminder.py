"""Tell the admin who still has picks to make before the next kickoff.

Driven by .github/workflows/pick-reminder.yml, which owns the schedule and
the secret. The app has no way to reach players -- sign-in is an
admin-assigned code, not an email -- so the reminder goes to whoever runs the
league, as a failed workflow run, and the nudge itself is a text in the
family chat. The list is in the run's summary.

The repository is public, and so are its Actions run summaries. Player names
are therefore left out of the summary unless the repository variable
ELOGIM_REMIND_SHOW_NAMES is "1" (only set that while the repo is private);
otherwise players are counted, not named, and the admin checks who is behind
in the app.

Quiet unless it has something to say: a week with nothing open, or everyone
already in, is a green run. So is a player whose first unpicked game is
still days off -- a Thursday reminder about Sunday is noise.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

# Owe a pick on a game kicking off within this many hours and you are on
# the list. 36 lets the Sunday-morning run reach Monday night (~33 h out)
# without the Thursday run nagging about a Sunday game three days away.
DEFAULT_WITHIN_HOURS = 36.0


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def behind(status: dict, now: datetime, within_hours: float) -> list[dict]:
    """The players who owe a pick on a game kicking off inside the window."""
    cutoff = now + timedelta(hours=within_hours)
    out = []
    for p in status.get("players", []):
        if not p.get("missing") or not p.get("next_deadline"):
            continue
        if _parse(p["next_deadline"]) <= cutoff:
            out.append(p)
    return out


def report(
    status: dict, late: list[dict], now: datetime, show_names: bool = False
) -> str:
    week = status.get("week")
    if not late:
        return f"Week {week}: everyone who needs to pick soon is in. Nothing to chase."
    lines = [f"## Week {week}: {len(late)} still to pick", ""]
    for i, p in enumerate(late, start=1):
        hours = (_parse(p["next_deadline"]) - now).total_seconds() / 3600
        who = p["username"] if show_names else f"Player {i}"
        lines.append(
            f"- **{who}** -- {p['picked']}/{p['open']} in, "
            f"next unpicked game kicks off in {hours:.0f} h ({p['next_deadline']})"
        )
    return "\n".join(lines)


class BouncedToLogin(Exception):
    """The app answered with its login page instead of the status."""


def fetch(base: str, token: str, attempts: int = 3) -> dict:
    # The free instance can be cold; the first request wakes it and may
    # time out doing so.
    req = urllib.request.Request(
        f"{base.rstrip('/')}/picks/status",
        headers={"Authorization": f"Bearer {token}"},
    )
    for i in range(attempts):
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                # A bad token is not an HTTP error: before_request redirects
                # to /login, urlopen follows it, and the answer is HTML.
                if resp.url.rstrip("/").endswith("/login"):
                    raise BouncedToLogin(
                        "the app redirected to /login. Either ELOGIM_SYNC_TOKEN "
                        "does not match the app's, or /picks/status is not "
                        "deployed yet."
                    )
                return json.load(resp)
        except (urllib.error.URLError, TimeoutError):
            if i == attempts - 1:
                raise
            time.sleep(20)
    raise AssertionError("unreachable")


def main() -> int:
    token = os.environ.get("SYNC_TOKEN", "")
    if not token:
        print("ELOGIM_SYNC_TOKEN is not set as a repository secret; cannot ask the app.")
        return 1
    base = os.environ.get("BASE") or ""
    if not base:
        print("## Not configured\n")
        print("Set the repository variable `ELOGIM_BASE_URL` to the app's address.")
        return 1
    within = float(os.environ.get("WITHIN_HOURS") or DEFAULT_WITHIN_HOURS)

    now = datetime.now(timezone.utc)
    try:
        status = fetch(base, token)
    except Exception as exc:  # noqa: BLE001
        # Still a failure, unlike the freshness alarm's quiet 503: a reminder
        # that did not run is one the admin needs to know about. But say
        # which failure this is, so it is not read as "someone is behind".
        print("## Could not ask the app who has picked\n")
        print(f"{type(exc).__name__}: {exc}")
        print("\nNo reminder was worked out, so nobody has been checked on.")
        return 1
    show_names = os.environ.get("SHOW_NAMES", "") == "1"
    late = behind(status, now, within)
    print(report(status, late, now, show_names=show_names))
    # Failing is the notification: GitHub emails the workflow's owner.
    return 1 if late else 0


if __name__ == "__main__":
    sys.exit(main())
