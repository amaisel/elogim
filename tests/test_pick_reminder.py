"""The judgement in scripts/pick_reminder.py: who is worth a nudge."""

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "pick_reminder", Path(__file__).parent.parent / "scripts" / "pick_reminder.py"
)
reminder = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reminder)

NOW = datetime(2026, 9, 24, 17, 7, tzinfo=timezone.utc)  # a Thursday


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def _status(*players):
    return {"week": 4, "open_games": 16, "players": list(players)}


def _p(name, missing, hours_out):
    return {
        "username": name,
        "picked": 16 - missing,
        "open": 16,
        "missing": missing,
        "next_deadline": _iso(NOW + timedelta(hours=hours_out)) if missing else None,
    }


def test_only_players_owing_a_game_inside_the_window_are_listed():
    status = _status(_p("cara", 16, 7), _p("bob", 3, 72), _p("alice", 0, 0))
    assert [p["username"] for p in reminder.behind(status, NOW, 36)] == ["cara"]


def test_everyone_in_is_a_quiet_run():
    status = _status(_p("alice", 0, 0))
    assert reminder.behind(status, NOW, 36) == []
    assert "Nothing to chase" in reminder.report(status, [], NOW)


def test_the_report_names_who_and_how_soon_when_asked():
    status = _status(_p("cara", 16, 7))
    text = reminder.report(status, reminder.behind(status, NOW, 36), NOW, show_names=True)
    assert "cara" in text and "0/16" in text and "7 h" in text


def test_names_stay_out_of_the_public_summary_by_default():
    status = _status(_p("cara", 16, 7), _p("bob", 3, 20))
    text = reminder.report(status, reminder.behind(status, NOW, 36), NOW)
    assert "cara" not in text and "bob" not in text
    assert "Player 1" in text and "Player 2" in text and "0/16" in text


def test_a_missing_token_fails_rather_than_passing_quietly(monkeypatch, capsys):
    monkeypatch.delenv("SYNC_TOKEN", raising=False)
    assert reminder.main() == 1
    assert "ELOGIM_SYNC_TOKEN" in capsys.readouterr().out


# --- The schedule: every kind of kickoff gets a reminder in time to act ---

import re  # noqa: E402
import urllib.error  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

ET = ZoneInfo("America/New_York")
WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "pick-reminder.yml"

# Scheduled runs can start well after their cron time. A reminder that lands
# after kickoff, or minutes before it, reaches nobody.
MIN_LEAD = timedelta(hours=1)


def _runs(start, end):
    """Every scheduled run of the workflow between two instants (UTC)."""
    # Only live lines: a commented-out run must not count as coverage.
    crons = re.findall(r'^\s*- cron:\s*"([^"]+)"', WORKFLOW.read_text(), re.M)
    assert crons, "no schedule found in the workflow"
    out = []
    t = start.replace(minute=0, second=0, microsecond=0)
    while t < end:
        for c in crons:
            minute, hour, _dom, _mon, dow = c.split()
            # cron: Sunday = 0; Python: Monday = 0.
            if int(hour) == t.hour and int(dow) == (t.weekday() + 1) % 7:
                out.append(t.replace(minute=int(minute)))
        t += timedelta(hours=1)
    return out


# Kickoff slots the NFL uses, one real date of each in the 2026 season.
KICKOFFS = {
    "Thursday night": datetime(2026, 10, 1, 20, 15, tzinfo=ET),
    "Sunday London morning": datetime(2026, 10, 11, 9, 30, tzinfo=ET),
    "Sunday 1 pm": datetime(2026, 10, 11, 13, 0, tzinfo=ET),
    "Sunday night": datetime(2026, 10, 11, 20, 20, tzinfo=ET),
    "Monday night": datetime(2026, 10, 12, 20, 15, tzinfo=ET),
    "Thanksgiving early": datetime(2026, 11, 26, 12, 30, tzinfo=ET),
    "Black Friday": datetime(2026, 11, 27, 15, 0, tzinfo=ET),
    "December Saturday 1 pm": datetime(2026, 12, 19, 13, 0, tzinfo=ET),
    "December Saturday night": datetime(2026, 12, 19, 20, 0, tzinfo=ET),
    "Christmas": datetime(2026, 12, 25, 13, 0, tzinfo=ET),
    "Monday night, standard time": datetime(2026, 12, 21, 20, 15, tzinfo=ET),
}


def test_every_kind_of_kickoff_is_reminded_about_in_time():
    missed = []
    for name, ko in KICKOFFS.items():
        ko = ko.astimezone(timezone.utc)
        runs = _runs(ko - timedelta(days=4), ko)
        if not any(
            MIN_LEAD <= ko - r <= timedelta(hours=reminder.DEFAULT_WITHIN_HOURS)
            for r in runs
        ):
            missed.append(name)
    assert missed == []


# --- Not reaching the app is its own message, not an empty failure ---


def _fail_fetch(monkeypatch, exc):
    monkeypatch.setenv("SYNC_TOKEN", "t")
    monkeypatch.setenv("BASE", "https://example.invalid")

    def boom(*a, **k):
        raise exc

    monkeypatch.setattr(reminder, "fetch", boom)


def test_an_unreachable_app_says_so_instead_of_failing_blank(monkeypatch, capsys):
    _fail_fetch(
        monkeypatch,
        urllib.error.HTTPError(
            "https://x/picks/status", 503, "Service Unavailable", {}, None
        ),
    )
    assert reminder.main() == 1
    out = capsys.readouterr().out
    assert "Could not ask the app" in out and "503" in out
    assert "still to pick" not in out


def test_a_bounce_to_login_names_the_token(monkeypatch, capsys):
    """A wrong token is redirected to the login page, which is HTML."""
    import io

    class LoginPage(io.BytesIO):
        url = "https://example.invalid/login"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setenv("SYNC_TOKEN", "stale")
    monkeypatch.setenv("BASE", "https://example.invalid")
    monkeypatch.setattr(
        reminder.urllib.request, "urlopen", lambda *a, **k: LoginPage(b"<html>")
    )
    assert reminder.main() == 1
    out = capsys.readouterr().out
    assert "Could not ask the app" in out and "ELOGIM_SYNC_TOKEN" in out


def test_a_missing_base_url_fails_and_says_which_variable(monkeypatch, capsys):
    """The live URL is a repository variable, not a default in this public
    code, so an unset one must fail loudly rather than ask nobody."""
    monkeypatch.setenv("SYNC_TOKEN", "t")
    monkeypatch.delenv("BASE", raising=False)
    assert reminder.main() == 1
    assert "ELOGIM_BASE_URL" in capsys.readouterr().out
