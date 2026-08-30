"""Regular-season readiness: bye weeks and a week nav that survives 27 weeks.

The preseason exercised at most five weeks and a full 32-team slate every
time. Both of the things covered here only start to matter once Weeks 1-18
are on the board.
"""

import os

import pytest

import elogim.data as data
from elogim.data import MAX_BYE_TEAMS, NFL_TEAMS, get_bye_teams, get_db, init_db
from elogim.weeks import (
    GROUP_POSTSEASON,
    GROUP_PRESEASON,
    GROUP_REGULAR,
    MAX_WEEK,
    MIN_WEEK,
    group_weeks,
    nav_group,
)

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


def _slate(db, week, resting=(), season=2026, season_type=2):
    """Store a week pairing off every team except those in `resting`."""
    playing = [a for a in NFL_TEAMS if a not in resting]
    for i in range(0, len(playing) - 1, 2):
        db.execute(
            """INSERT INTO games (season, week, home_team, away_team, season_type)
               VALUES (?, ?, ?, ?, ?)""",
            (season, week, playing[i], playing[i + 1], season_type),
        )
    db.commit()


def _abbrs(byes):
    return {t["abbr"] for t in byes}


# ── Bye weeks ────────────────────────────────────────────


def test_full_slate_has_nobody_on_bye(db):
    _slate(db, 1)
    assert get_bye_teams(db, 2026, 1) == []


def test_names_the_teams_with_no_game_that_week(db):
    _slate(db, 7, resting=("KC", "BAL", "SF", "DAL"))
    assert _abbrs(get_bye_teams(db, 2026, 7)) == {"KC", "BAL", "SF", "DAL"}


def test_bye_teams_carry_their_full_name(db):
    _slate(db, 7, resting=("KC", "BAL"))
    names = {t["name"] for t in get_bye_teams(db, 2026, 7)}
    assert names == {"Kansas City Chiefs", "Baltimore Ravens"}


def test_bye_teams_are_ordered_by_elo(db):
    _slate(db, 7, resting=("KC", "BAL", "SF", "DAL"))
    for abbr, elo in [("KC", 1700), ("BAL", 1600), ("SF", 1500), ("DAL", 1400)]:
        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (elo, abbr))
    db.commit()
    assert [t["abbr"] for t in get_bye_teams(db, 2026, 7)] == ["KC", "BAL", "SF", "DAL"]


def test_an_unsynced_week_reports_no_byes_rather_than_all_32(db):
    """The empty-week case must not read as "every team is on bye"."""
    assert get_bye_teams(db, 2026, 7) == []


def test_a_half_synced_week_reports_no_byes(db):
    """Sunday morning: a few games are in, the rest have not arrived yet.

    Naming the two dozen teams whose games are still missing would be worse
    than saying nothing, so the count is bounded by MAX_BYE_TEAMS.
    """
    db.execute(
        """INSERT INTO games (season, week, home_team, away_team, season_type)
           VALUES (2026, 7, 'KC', 'BAL', 2)"""
    )
    db.commit()
    assert get_bye_teams(db, 2026, 7) == []


def test_the_largest_real_bye_week_still_reports(db):
    resting = tuple(list(NFL_TEAMS)[:MAX_BYE_TEAMS])
    _slate(db, 7, resting=resting)
    assert _abbrs(get_bye_teams(db, 2026, 7)) == set(resting)


def test_one_team_over_the_bound_reports_nothing(db):
    resting = tuple(list(NFL_TEAMS)[: MAX_BYE_TEAMS + 2])
    _slate(db, 7, resting=resting)
    assert get_bye_teams(db, 2026, 7) == []


def test_preseason_weeks_have_no_byes(db):
    """Most of the league sits out a preseason week; that is not a bye."""
    _slate(db, -2, resting=("KC", "BAL"), season_type=1)
    assert get_bye_teams(db, 2026, -2) == []


def test_postseason_weeks_have_no_byes(db):
    """Eighteen teams are idle in the Wild Card round because they are out."""
    _slate(db, 19, resting=("KC", "BAL"), season_type=3)
    assert get_bye_teams(db, 2026, 19) == []


def test_byes_are_scoped_to_the_season(db):
    _slate(db, 7, resting=("KC", "BAL"))
    _slate(db, 7, resting=(), season=2025)
    assert _abbrs(get_bye_teams(db, 2026, 7)) == {"KC", "BAL"}
    assert get_bye_teams(db, 2025, 7) == []


# ── Week navigation grouping ─────────────────────────────


def test_nav_group_splits_the_calendar_in_three():
    assert nav_group(-4) == GROUP_PRESEASON
    assert nav_group(-1) == GROUP_PRESEASON
    assert nav_group(1) == GROUP_REGULAR
    assert nav_group(18) == GROUP_REGULAR
    assert nav_group(19) == GROUP_POSTSEASON
    assert nav_group(23) == GROUP_POSTSEASON


def test_every_usable_week_lands_in_exactly_one_group():
    weeks = [w for w in range(MIN_WEEK, MAX_WEEK + 1) if w != 0]
    grouped = group_weeks(weeks)
    assert sum(len(ws) for _, ws in grouped) == len(weeks)
    assert sorted(w for _, ws in grouped for w in ws) == weeks


def test_groups_come_back_in_calendar_order():
    grouped = group_weeks([23, 1, -3, 19, 18])
    assert [name for name, _ in grouped] == [
        GROUP_PRESEASON,
        GROUP_REGULAR,
        GROUP_POSTSEASON,
    ]
    assert [ws for _, ws in grouped] == [[-3], [1, 18], [19, 23]]


def test_empty_groups_are_dropped():
    """A season synced only from Week 1 must not render two empty headings."""
    assert group_weeks([1, 2, 3]) == [(GROUP_REGULAR, [1, 2, 3])]


def test_no_weeks_at_all_groups_to_nothing():
    assert group_weeks([]) == []


# ── Rendering, end to end ────────────────────────────────


def _signed_in(monkeypatch):
    monkeypatch.setattr("elogim.app._sync_if_stale", lambda *a, **k: None)
    from elogim.app import app
    from elogim.data import create_player

    app.config["TESTING"] = True
    client = app.test_client()
    conn = get_db()
    with client.session_transaction() as sess:
        sess["user_id"] = create_player(conn, "alex", "1234")["id"]
    conn.close()
    return client


def test_the_week_nav_labels_each_phase(db, monkeypatch):
    _slate(db, -2, resting=(), season_type=1)
    _slate(db, 3)
    _slate(db, 19, season_type=3)
    client = _signed_in(monkeypatch)

    body = client.get("/week/3").data.decode()

    for label in (GROUP_PRESEASON, GROUP_REGULAR, GROUP_POSTSEASON):
        assert label in body
    # Every week stays one click away — grouping must not hide the preseason
    # board once the pointer has moved past it.
    assert 'href="/week/-2"' in body
    assert 'href="/week/19"' in body


def test_a_regular_week_names_the_teams_on_bye(db, monkeypatch):
    _slate(db, 7, resting=("KC", "BAL"))
    client = _signed_in(monkeypatch)

    body = client.get("/week/7").data.decode()

    assert "On bye" in body
    assert "Kansas City Chiefs" in body


def test_a_preseason_week_shows_no_bye_line(db, monkeypatch):
    _slate(db, -2, resting=("KC", "BAL"), season_type=1)
    client = _signed_in(monkeypatch)

    assert "On bye" not in client.get("/week/-2").data.decode()


def test_the_scoreboard_names_the_phase_it_is_counting(db, monkeypatch):
    _slate(db, -2, season_type=1)
    _slate(db, 1)
    client = _signed_in(monkeypatch)

    assert "Your Points &middot; Preseason" in client.get("/week/-2").data.decode()
    assert "Your Points &middot; Season" in client.get("/week/1").data.decode()
