"""Preseason must be pickable but must not affect Elo or season scoring."""

import os

import pytest

import elogim.data as data
from elogim.data import enter_score, get_db, init_db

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


def _add_game(db, season=2026, week=1, home="KC", away="BAL", season_type=2):
    row = db.execute(
        """INSERT INTO games (season, week, home_team, away_team, season_type)
           VALUES (?, ?, ?, ?, ?) RETURNING id""",
        (season, week, home, away, season_type),
    ).fetchone()
    db.commit()
    return row["id"]


def _elo(db, abbr):
    return db.execute("SELECT elo FROM teams WHERE abbr = ?", (abbr,)).fetchone()["elo"]


def test_enter_score_ignores_elo_for_preseason(db):
    before_kc, before_bal = _elo(db, "KC"), _elo(db, "BAL")
    gid = _add_game(db, week=-2, season_type=1)
    enter_score(db, gid, 31, 3)
    assert _elo(db, "KC") == before_kc
    assert _elo(db, "BAL") == before_bal


def test_enter_score_still_updates_elo_for_regular_season(db):
    before_kc = _elo(db, "KC")
    gid = _add_game(db, week=1, season_type=2)
    enter_score(db, gid, 31, 3)
    assert _elo(db, "KC") > before_kc


def test_preseason_game_is_marked_completed(db):
    gid = _add_game(db, week=-2, season_type=1)
    enter_score(db, gid, 31, 3)
    row = db.execute("SELECT completed, home_score FROM games WHERE id = ?", (gid,)).fetchone()
    assert row["completed"] == 1
    assert row["home_score"] == 31


from elogim.data import get_leaderboard, get_or_create_user, get_scoreboard, make_pick
from elogim.models import get_model_accuracy
from elogim.weeks import PHASE_PRESEASON, PHASE_REGULAR


def _completed_game(db, week, season_type, home_score, away_score, season=2026):
    gid = _add_game(db, season=season, week=week, season_type=season_type)
    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1 WHERE id = ?",
        (home_score, away_score, gid),
    )
    db.commit()
    return gid


def test_scoreboard_and_leaderboard_ignore_preseason(db):
    alice = get_or_create_user(db, "alice")

    # One preseason game and one regular game, both picked confidently and
    # both won by the home team.
    pre = _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
    reg = _completed_game(db, week=1, season_type=2, home_score=24, away_score=17)
    for gid in (pre, reg):
        db.execute(
            "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
            (alice["id"], gid, "KC", 0.9),
        )
    db.commit()

    regular = get_scoreboard(db, 2026, alice["id"], phase=PHASE_REGULAR)
    preseason = get_scoreboard(db, 2026, alice["id"], phase=PHASE_PRESEASON)

    assert regular["total_games"] == 1
    assert preseason["total_games"] == 1

    reg_board = get_leaderboard(db, 2026, phase=PHASE_REGULAR)
    pre_board = get_leaderboard(db, 2026, phase=PHASE_PRESEASON)
    assert reg_board[0]["picks"] == 1
    assert pre_board[0]["picks"] == 1
    # Same pick on both, so identical points — but counted separately, not summed.
    assert reg_board[0]["points"] == pre_board[0]["points"]


def test_scoreboard_defaults_to_regular_season(db):
    alice = get_or_create_user(db, "alice")
    _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
    board = get_scoreboard(db, 2026, alice["id"])
    assert board["total_games"] == 0


def test_model_accuracy_ignores_preseason(db):
    from elogim.models import BaseModel, clear_models, register_model

    class Stub(BaseModel):
        @property
        def name(self) -> str:
            return "Stub"

        def predict(self, game) -> float:
            return 0.6

        def update(self, game, home_score, away_score) -> None:
            return None

        def season_reset(self) -> None:
            return None

    register_model(Stub())
    try:
        pre = _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
        reg = _completed_game(db, week=1, season_type=2, home_score=24, away_score=17)
        for gid in (pre, reg):
            db.execute(
                """INSERT INTO model_predictions (model_name, game_id, home_prob, spread)
                   VALUES (?, ?, ?, ?)""",
                ("Stub", gid, 0.6, -3.0),
            )
        db.commit()

        regular = get_model_accuracy(db, 2026, phase=PHASE_REGULAR)
        preseason = get_model_accuracy(db, 2026, phase=PHASE_PRESEASON)
        assert regular["Stub"]["total"] == 1
        assert preseason["Stub"]["total"] == 1
    finally:
        clear_models()


def test_sync_week_stores_preseason_games(db, monkeypatch):
    """A preseason internal week must fetch ESPN seasontype=1 and store the
    games with season_type = 1."""
    import elogim.espn as espn

    captured = {}

    def fake_fetch(season, week, season_type=2, timeout=15):
        captured["season"] = season
        captured["week"] = week
        captured["season_type"] = season_type
        return [
            {
                "espn_id": "401700001",
                "home_team": "KC",
                "away_team": "BAL",
                "home_score": None,
                "away_score": None,
                "kickoff": "2026-08-21T00:00Z",
                "status": "STATUS_SCHEDULED",
                "neutral": False,
                "season_type": season_type,
            }
        ]

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    result = espn.sync_week(db, 2026, -2)

    assert captured["week"] == 3       # internal -2 -> ESPN preseason week 3
    assert captured["season_type"] == 1
    assert result["inserted"] == 1

    row = db.execute("SELECT week, season_type FROM games WHERE espn_id = ?", ("401700001",)).fetchone()
    assert row["week"] == -2
    assert row["season_type"] == 1


def test_sync_week_route_stores_preseason_at_negative_week(db, monkeypatch):
    """Regression test: POST /sync-week/<week> must store the game at the
    NEGATIVE internal week, not the positive ESPN week it converts to.

    do_sync_week previously converted the internal week to an ESPN week
    (internal_to_espn) and then passed that already-converted value to
    espn.sync_week as its "week" argument. sync_week takes an INTERNAL week
    and inserts it verbatim into games.week, so the route was storing
    preseason (and postseason) games under the wrong week number.
    """
    import elogim.espn as espn
    from elogim.app import app
    from elogim.data import get_or_create_user

    def fake_fetch(season, week, season_type=2, timeout=15):
        assert week == 3          # internal -2 -> ESPN preseason week 3
        assert season_type == 1
        return [
            {
                "espn_id": "401700002",
                "home_team": "KC",
                "away_team": "BAL",
                "home_score": None,
                "away_score": None,
                "kickoff": "2026-08-21T00:00Z",
                "status": "STATUS_SCHEDULED",
                "neutral": False,
                "season_type": season_type,
            }
        ]

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)

    alice = get_or_create_user(db, "alice")

    app.config["TESTING"] = True
    with app.test_client() as client:
        with client.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        resp = client.post("/sync-week/-2")

    assert resp.status_code == 200
    assert resp.get_json()["inserted"] == 1

    row = db.execute(
        "SELECT week, season_type FROM games WHERE espn_id = ?", ("401700002",)
    ).fetchone()
    assert row["week"] == -2
    assert row["season_type"] == 1


from elogim.data import advance_week, set_setting
from elogim.elo import regress_to_mean


def _set_current(db, season, week):
    set_setting(db, "current_season", str(season))
    set_setting(db, "current_week", str(week))
    db.commit()


def _set_elo(db, abbr, elo):
    """Move a team off the 1500 seed so mean reversion is observable.

    Every team is seeded at INITIAL_ELO, and regress_to_mean(1500) == 1500,
    so an assertion about reversion is vacuous unless the rating differs
    from the mean first.
    """
    db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (elo, abbr))
    db.commit()


def test_advance_from_preseason_reaches_week_one(db):
    _completed_game(db, week=-1, season_type=1, home_score=10, away_score=7)
    _add_game(db, week=1, season_type=2)  # Week 1 synced, still scheduled
    _set_current(db, 2026, -1)

    advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    week = db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"]
    assert season == "2026"   # must NOT roll to 2027
    assert week == "1"        # skips the empty week 0


def test_advance_refuses_when_next_week_not_synced(db):
    _set_elo(db, "KC", 1600.0)
    before_kc = _elo(db, "KC")
    _completed_game(db, week=-1, season_type=1, home_score=10, away_score=7)
    _set_current(db, 2026, -1)

    with pytest.raises(ValueError, match="[Ss]ync"):
        advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    week = db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"]
    assert season == "2026"
    assert week == "-1"                  # settings untouched
    assert _elo(db, "KC") == before_kc    # no mean reversion applied


def test_advance_refuses_at_end_of_regular_season_when_postseason_unsynced(db):
    _set_elo(db, "KC", 1600.0)
    before_kc = _elo(db, "KC")
    _completed_game(db, week=18, season_type=2, home_score=10, away_score=7)
    _set_current(db, 2026, 18)

    with pytest.raises(ValueError, match="[Ss]ync"):
        advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    assert season == "2026"
    assert _elo(db, "KC") == before_kc


def test_advance_refuses_mid_postseason_when_next_round_unsynced(db):
    """A completed Wild Card week with the Divisional round not yet synced is
    NOT the end of the season. Gating the rollover on season type alone would
    regress every team's Elo here."""
    _set_elo(db, "KC", 1600.0)
    before_kc = _elo(db, "KC")
    _completed_game(db, week=19, season_type=3, home_score=20, away_score=17)
    _set_current(db, 2026, 19)

    with pytest.raises(ValueError, match="[Ss]ync"):
        advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    assert season == "2026"
    assert _elo(db, "KC") == before_kc


def test_advance_refuses_on_pro_bowl_week_when_super_bowl_unsynced(db):
    """Week 22 always has zero games and its "next week" is empty until the
    Super Bowl syncs — that must not look like the end of the season."""
    _set_elo(db, "KC", 1600.0)
    before_kc = _elo(db, "KC")
    _set_current(db, 2026, 22)

    with pytest.raises(ValueError, match="[Ss]ync"):
        advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    assert season == "2026"
    assert _elo(db, "KC") == before_kc


def test_advance_skips_empty_pro_bowl_week(db):
    _completed_game(db, week=21, season_type=3, home_score=20, away_score=17)
    _add_game(db, week=23, season_type=3)  # Super Bowl; week 22 Pro Bowl is empty
    _set_current(db, 2026, 21)

    advance_week(db)

    week = db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"]
    assert week == "23"


def test_advance_rolls_over_after_super_bowl(db):
    _set_elo(db, "KC", 1600.0)
    before_kc = _elo(db, "KC")
    _completed_game(db, week=23, season_type=3, home_score=20, away_score=17)
    _set_current(db, 2026, 23)

    advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    week = db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"]
    assert season == "2027"
    assert week == "1"
    assert _elo(db, "KC") != before_kc
    assert _elo(db, "KC") == pytest.approx(regress_to_mean(before_kc))


def test_advance_still_refuses_while_games_incomplete(db):
    _add_game(db, week=1, season_type=2)  # scheduled, not completed
    _add_game(db, week=2, season_type=2)
    _set_current(db, 2026, 1)

    with pytest.raises(ValueError, match="incomplete"):
        advance_week(db)

    week = db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"]
    assert week == "1"


from elogim.data import add_game


def test_add_game_at_negative_week_is_preseason(db):
    """Regression: add_game must derive season_type from the week.

    The Add Game form accepts weeks down to -4. Inserting without an explicit
    season_type let the column DEFAULT 2 stand, so an admin-added preseason
    game was displayed under the preseason but treated as regular season
    everywhere it mattered: it moved teams.elo and scored on the regular
    leaderboard.
    """
    alice = get_or_create_user(db, "alice")
    before_kc, before_bal = _elo(db, "KC"), _elo(db, "BAL")

    gid = add_game(db, 2026, -2, "KC", "BAL")

    row = db.execute("SELECT season_type FROM games WHERE id = ?", (gid,)).fetchone()
    assert row["season_type"] == 1

    db.execute(
        "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
        (alice["id"], gid, "KC", 0.9),
    )
    db.commit()
    enter_score(db, gid, 31, 3)

    # Elo untouched by a preseason result.
    assert _elo(db, "KC") == before_kc
    assert _elo(db, "BAL") == before_bal

    # Scores on the preseason board only.
    assert get_scoreboard(db, 2026, alice["id"], phase=PHASE_REGULAR)["total_games"] == 0
    assert get_scoreboard(db, 2026, alice["id"], phase=PHASE_PRESEASON)["total_games"] == 1
    assert get_leaderboard(db, 2026, phase=PHASE_REGULAR)[0]["picks"] == 0
    assert get_leaderboard(db, 2026, phase=PHASE_PRESEASON)[0]["picks"] == 1


def test_add_game_at_regular_week_stays_regular(db):
    gid = add_game(db, 2026, 5, "KC", "BAL")
    row = db.execute("SELECT season_type FROM games WHERE id = ?", (gid,)).fetchone()
    assert row["season_type"] == 2


def test_add_game_at_postseason_week_is_postseason(db):
    gid = add_game(db, 2026, 23, "KC", "BAL")
    row = db.execute("SELECT season_type FROM games WHERE id = ?", (gid,)).fetchone()
    assert row["season_type"] == 3


def test_sync_week_derives_season_type_from_the_week(db, monkeypatch):
    """sync_week must derive the ESPN season type from the internal week.

    It used to compute `espn_week, _ = internal_to_espn(week)` and then hand
    fetch_week the CALLER's season_type (default 2), so an unqualified
    sync_week(db, 2026, -2) fetched REGULAR week 3 and filed those games under
    internal week -2.
    """
    import elogim.espn as espn

    captured = {}

    def fake_fetch(season, week, season_type=2, timeout=15):
        captured["week"] = week
        captured["season_type"] = season_type
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)

    espn.sync_week(db, 2026, -2)  # no explicit season_type
    assert captured == {"week": 3, "season_type": 1}

    espn.sync_week(db, 2026, 20)  # Divisional round
    assert captured == {"week": 2, "season_type": 3}

    espn.sync_week(db, 2026, 3)
    assert captured == {"week": 3, "season_type": 2}


def test_sync_scores_derives_season_type_from_the_week(db, monkeypatch):
    import elogim.espn as espn

    captured = {}

    def fake_fetch(season, week, season_type=2, timeout=15):
        captured["week"] = week
        captured["season_type"] = season_type
        return []

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    espn.sync_scores(db, 2026, -2)
    assert captured == {"week": 3, "season_type": 1}


def test_postseason_scores_on_the_regular_board_and_moves_elo(db):
    """The playoffs (season_type 3) belong to the REGULAR phase.

    phase_clause's regular branch is `season_type >= 2`, not `= 2`, and the
    Elo guards are `!= 1`, not `== 2`. Without a postseason fixture both
    narrowings pass the rest of the suite while silently dropping every
    playoff game from the leaderboard and freezing Elo through January.
    """
    from elogim.app import _update_elo_for_completed

    alice = get_or_create_user(db, "alice")
    before_kc, before_buf = _elo(db, "KC"), _elo(db, "BUF")

    # (b1) enter_score's guard: a playoff result must move Elo.
    wc = _add_game(db, week=19, home="KC", away="BAL", season_type=3)
    db.execute(
        "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
        (alice["id"], wc, "KC", 0.9),
    )
    db.commit()
    enter_score(db, wc, 27, 20)
    assert _elo(db, "KC") > before_kc

    # (b2) _update_elo_for_completed's `season_type != 1` guard, i.e. the
    # ESPN sync path, must also apply Elo to a playoff game.
    div = _completed_game(db, week=20, season_type=3, home_score=31, away_score=17)
    db.execute("UPDATE games SET home_team = 'BUF', away_team = 'MIA' WHERE id = ?", (div,))
    db.commit()
    _update_elo_for_completed(db, 2026, 20)
    assert _elo(db, "BUF") > before_buf
    assert db.execute(
        "SELECT elo_applied FROM games WHERE id = ?", (div,)
    ).fetchone()["elo_applied"] == 1

    # (a) counted on the REGULAR board...
    assert get_scoreboard(db, 2026, alice["id"], phase=PHASE_REGULAR)["total_games"] == 2
    reg_board = get_leaderboard(db, 2026, phase=PHASE_REGULAR)
    assert reg_board[0]["picks"] == 1
    assert reg_board[0]["correct"] == 1

    # (c) ...and absent from the preseason board.
    assert get_scoreboard(db, 2026, alice["id"], phase=PHASE_PRESEASON)["total_games"] == 0
    assert get_leaderboard(db, 2026, phase=PHASE_PRESEASON)[0]["picks"] == 0
