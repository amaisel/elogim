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
    weeks = [w for w in range(1, MAX_WEEK + 1)]
    grouped = group_weeks(weeks)
    assert sum(len(ws) for _, ws in grouped) == len(weeks)
    assert sorted(w for _, ws in grouped for w in ws) == weeks


def test_groups_come_back_in_calendar_order():
    grouped = group_weeks([23, 1, -3, 19, 18])
    assert [name for name, _ in grouped] == [
        GROUP_REGULAR,
        GROUP_POSTSEASON,
    ]
    assert [ws for _, ws in grouped] == [[1, 18], [19, 23]]


def test_group_weeks_hides_preseason():
    assert group_weeks([-4, -1, 1, 2]) == [(GROUP_REGULAR, [1, 2])]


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

    assert GROUP_PRESEASON not in body
    assert GROUP_REGULAR in body
    assert GROUP_POSTSEASON in body
    assert 'href="/week/-2"' not in body
    assert 'href="/week/19"' in body


def test_a_regular_week_names_the_teams_on_bye(db, monkeypatch):
    _slate(db, 7, resting=("KC", "BAL"))
    client = _signed_in(monkeypatch)

    body = client.get("/week/7").data.decode()

    assert "On bye" in body
    assert "Kansas City Chiefs" in body


def test_a_preseason_week_is_not_on_the_site(db, monkeypatch):
    _slate(db, -2, resting=("KC", "BAL"), season_type=1)
    _slate(db, 1)
    client = _signed_in(monkeypatch)

    resp = client.get("/week/-2")
    assert resp.status_code == 302
    assert "Preseason" not in client.get("/week/1").data.decode()


def test_the_scoreboard_names_the_season_board(db, monkeypatch):
    _slate(db, 1)
    client = _signed_in(monkeypatch)

    assert "Your Points &middot; Season" in client.get("/week/1").data.decode()
    assert "Your Points &middot; Preseason" not in client.get("/week/1").data.decode()


# ── Leaderboard: the week and the season, side by side ───


def _completed(db, week, home="KC", away="BAL", home_score=24, away_score=17, season=2026):
    st = 1 if week < 0 else (3 if week > 18 else 2)
    row = db.execute(
        """INSERT INTO games (season, week, home_team, away_team, season_type,
                              home_score, away_score, completed)
           VALUES (?, ?, ?, ?, ?, ?, ?, 1) RETURNING id""",
        (season, week, home, away, st, home_score, away_score),
    ).fetchone()
    db.commit()
    return row["id"]


def _pick(db, username, game_id, home_prob):
    from elogim.data import create_player

    row = db.execute(
        "SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    uid = row["id"] if row else create_player(db, username, "1234")["id"]
    db.execute(
        "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
        (uid, game_id, "KC" if home_prob >= 0.5 else "BAL", home_prob),
    )
    db.commit()


def _by_name(board):
    return {s["username"]: s for s in board}


def test_the_week_column_counts_only_that_week(db):
    """The season total keeps every graded pick; the week column keeps one."""
    from elogim.data import brier_points, get_leaderboard

    _pick(db, "alex", _completed(db, 1), 0.9)
    _pick(db, "alex", _completed(db, 2), 0.8)

    alex = _by_name(get_leaderboard(db, 2026, week=2))["alex"]

    assert alex["week_points"] == round(brier_points(0.8, 1.0), 1)
    assert alex["points"] == round(brier_points(0.9, 1.0) + brier_points(0.8, 1.0), 1)
    assert alex["week_picks"] == 1
    assert alex["picks"] == 2


def test_ranking_stays_on_the_season_not_the_week(db):
    """Whoever won the week does not jump the standings."""
    from elogim.data import get_leaderboard

    early = _completed(db, 1)
    late = _completed(db, 2)
    # alex banked Week 1 and coasted; sam did the reverse.
    _pick(db, "alex", early, 0.95)
    _pick(db, "alex", late, 0.45)
    _pick(db, "sam", early, 0.05)
    _pick(db, "sam", late, 0.95)

    board = get_leaderboard(db, 2026, week=2)

    assert [s["username"] for s in board] == ["alex", "sam"]
    assert _by_name(board)["sam"]["week_best"] is True
    assert _by_name(board)["alex"]["week_best"] is False


def test_a_week_with_nothing_graded_reports_no_points_not_zero(db):
    """Zero is a real score. A Thursday with no finals is not the same thing."""
    from elogim.data import get_leaderboard

    _pick(db, "alex", _completed(db, 1), 0.9)
    db.execute(
        """INSERT INTO games (season, week, home_team, away_team, season_type)
           VALUES (2026, 2, 'SF', 'DAL', 2)"""
    )
    db.commit()

    alex = _by_name(get_leaderboard(db, 2026, week=2))["alex"]

    assert alex["week_points"] is None
    assert alex["week_picks"] == 0
    assert alex["week_best"] is False


def test_nobody_is_crowned_when_no_week_is_asked_for(db):
    from elogim.data import get_leaderboard

    _pick(db, "alex", _completed(db, 1), 0.9)

    alex = _by_name(get_leaderboard(db, 2026))["alex"]

    assert alex["week_points"] is None
    assert alex["week_best"] is False
    assert alex["points"] is not None


def test_a_tied_best_week_flags_everyone_tied(db):
    from elogim.data import get_leaderboard

    game = _completed(db, 3)
    _pick(db, "alex", game, 0.7)
    _pick(db, "sam", game, 0.7)
    _pick(db, "jo", game, 0.2)

    board = _by_name(get_leaderboard(db, 2026, week=3))

    assert board["alex"]["week_best"] is True
    assert board["sam"]["week_best"] is True
    assert board["jo"]["week_best"] is False


def test_a_player_who_sat_the_week_out_still_shows_a_season_total(db):
    from elogim.data import get_leaderboard

    _pick(db, "alex", _completed(db, 1), 0.9)
    _pick(db, "sam", _completed(db, 2, home="SF", away="DAL"), 0.9)

    board = _by_name(get_leaderboard(db, 2026, week=2))

    assert board["alex"]["week_points"] is None
    assert board["alex"]["points"] != 0
    assert board["sam"]["week_best"] is True


def test_the_week_column_respects_the_phase_split(db):
    """A preseason week's points must not surface on the regular board."""
    from elogim.data import PHASE_PRESEASON, get_leaderboard

    _pick(db, "alex", _completed(db, -2), 0.9)

    regular = _by_name(get_leaderboard(db, 2026, week=-2))["alex"]
    preseason = _by_name(get_leaderboard(db, 2026, phase=PHASE_PRESEASON, week=-2))["alex"]

    assert regular["week_points"] is None
    assert preseason["week_points"] is not None


def test_the_leaderboard_names_both_columns(db, monkeypatch):
    _slate(db, 7, resting=("KC", "BAL"))
    client = _signed_in(monkeypatch)

    body = client.get("/week/7").data.decode()

    assert ">Wk 7</th>" in body
    assert ">Season</th>" in body
