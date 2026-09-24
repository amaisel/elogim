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


def test_the_report_names_who_and_how_soon():
    status = _status(_p("cara", 16, 7))
    text = reminder.report(status, reminder.behind(status, NOW, 36), NOW)
    assert "cara" in text and "0/16" in text and "7 h" in text


def test_a_missing_token_fails_rather_than_passing_quietly(monkeypatch, capsys):
    monkeypatch.delenv("SYNC_TOKEN", raising=False)
    assert reminder.main() == 1
    assert "ELOGIM_SYNC_TOKEN" in capsys.readouterr().out
