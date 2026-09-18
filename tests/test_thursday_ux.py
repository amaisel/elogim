"""Coverage for the fixes that make a live family test usable.

- an admin can reach an UPCOMING week (one with no games yet)
- kickoffs carry a machine-readable UTC timestamp for client-side localising
- an empty allowlist does not make everyone an admin on a real deploy
- the empty state does not print "Week -2"
"""

import os
import sys
from datetime import datetime, timezone

import pytest

import elogim.data as data
from elogim.data import get_db, get_or_create_user, init_db, set_setting

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["game_live", "picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]


# A few hours before WEEK_ONE_OPENER kicks off. Two of these tests render a
# card you can still pick, which is only true before kickoff -- is_game_locked
# compares the kickoff against the wall clock, so on 2026-09-11 they began
# failing on their own, with no commit touching them.
#
# Freeze the clock rather than move the fixture forward. The opener is a
# Thursday-night game and this whole file is about how that card looks; a
# kickoff kept "a few days out" would drift across weekdays and quietly stop
# testing Thursday. Moving it would also contradict
# test_kickoff_carries_an_iso_utc_timestamp_for_the_browser, which pins the
# literal timestamp.
FROZEN_NOW = datetime(2026, 9, 10, 18, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def before_kickoff(monkeypatch):
    """Hold the clock at FROZEN_NOW, so 'has this kicked off yet' is a fact
    about the fixture rather than about the day the suite happens to run."""

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return FROZEN_NOW if tz is not None else FROZEN_NOW.replace(tzinfo=None)

    monkeypatch.setattr(data, "datetime", _Frozen)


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


WEEK_ONE_OPENER = {
    "espn_id": "401800001",
    "home_team": "HOU",
    "away_team": "LV",
    "home_score": None,
    "away_score": None,
    "kickoff": "2026-09-11T00:20Z",
    "status": "STATUS_SCHEDULED",
    "neutral": False,
    "season_type": 2,
}


@pytest.fixture
def client(db, monkeypatch):
    def fake_fetch(season, week, season_type=2, timeout=15):
        if (week, season_type) != (1, 2):
            return []
        return [dict(WEEK_ONE_OPENER)]

    import elogim.espn as espn

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)

    from elogim.app import app

    app.config["TESTING"] = True
    alice = get_or_create_user(db, "alice")
    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        yield c


def test_admin_can_fetch_a_week_that_has_no_games_yet(db, client):
    """/sync now reaches the upcoming slate on its own, but this route stays
    as the admin escape hatch for any week /sync will not pull."""
    set_setting(db, "current_week", "2")
    db.commit()

    assert b'href="/week/1"' not in client.get("/").data

    resp = client.post("/sync-week/1")
    assert resp.status_code == 200
    assert resp.get_json()["inserted"] == 1

    row = db.execute(
        "SELECT week, season_type FROM games WHERE espn_id = ?", ("401800001",)
    ).fetchone()
    assert row["week"] == 1
    assert row["season_type"] == 2

    body = client.get("/").data
    assert b'href="/week/1"' in body
    assert b"slider-" in client.get("/week/1").data


def test_sync_week_does_not_store_a_built_in_elo_model(db, client):
    """Live Elo is computed from team ratings on each render. A stored
    '538 Elo' snapshot froze every home team at 56.9% (home-field with
    equal ratings) and looked like a second, disagreeing model."""
    client.post("/sync-week/1")

    gid = db.execute(
        "SELECT id FROM games WHERE espn_id = ?", ("401800001",)
    ).fetchone()["id"]
    count = db.execute(
        "SELECT COUNT(*) AS c FROM model_predictions WHERE game_id = ?", (gid,)
    ).fetchone()["c"]
    assert count == 0

    body = client.get("/week/1").data.decode()
    assert "538 Elo" not in body
    assert "model " in body


def test_stale_538_elo_rows_are_not_shown(db, client):
    """Rows left in model_predictions after the built-in model was retired
    must not render next to the live Elo estimate.

    Ratings are moved off 1500 so live Elo prints a number no stale row
    carries — 56.9% is the frozen value the retired snapshot stored back
    when home-field was 48 Elo, and nothing live produces it now.
    """
    client.post("/sync-week/1")
    gid = db.execute(
        "SELECT id FROM games WHERE espn_id = ?", ("401800001",)
    ).fetchone()["id"]
    db.execute("UPDATE games SET home_team = 'CIN', away_team = 'TB' WHERE id = ?", (gid,))
    db.execute("UPDATE teams SET elo = 1476 WHERE abbr = 'CIN'")
    db.execute("UPDATE teams SET elo = 1484 WHERE abbr = 'TB'")
    db.execute(
        """INSERT INTO model_predictions (model_name, game_id, home_prob, spread)
           VALUES (?, ?, ?, ?)""",
        ("538 Elo", gid, 0.5687, -1.6),
    )
    db.commit()

    body = client.get("/week/1").data.decode()
    assert "538 Elo" not in body
    assert "56.9" not in body
    assert "model " in body.lower()
    # The card names the favourite only; the underdog's share is its complement,
    # and printing both put two model numbers on a card that leads with yours.
    assert "Model: CIN 55%" in body
    assert "45.4" not in body


def test_sync_week_rejects_a_week_outside_the_season(db, client):
    resp = client.post("/sync-week/99")
    assert resp.status_code == 400
    resp = client.post("/sync-week/0")
    assert resp.status_code == 400


def test_page_offers_exactly_one_sync_control(db, client):
    """Two buttons that both said "get games from ESPN" made the admin pick
    between them; /sync now covers every week they were choosing among."""
    body = client.get("/").data.decode()
    assert 'id="sync-btn"' in body
    assert body.count("<button") == body.count("</button>")
    assert 'id="sync-week-select"' not in body
    assert "syncSpecificWeek" not in body
    assert ">Fetch<" not in body


def test_kickoff_carries_an_iso_utc_timestamp_for_the_browser(db, client):
    """The server renders UTC, which shows Thursday's 8pm ET opener as
    "Fri Aug 21". The raw timestamp lets the browser fix that per-viewer."""
    client.post("/sync-week/1")
    body = client.get("/week/1").data.decode()

    assert 'data-kickoff="2026-09-11T00:20Z"' in body
    assert "UTC" in body


def test_empty_state_names_the_week_in_words(db, client):
    set_setting(db, "current_week", "1")
    db.commit()
    body = client.get("/week/1").data.decode()
    assert "No games scheduled for Week 1." in body
    assert "Week -2" not in body


def _fresh_app(monkeypatch, **env):
    """Re-import elogim.app so module-level env reads take effect."""
    for key in ("ELOGIM_ADMIN_USERS", "SECRET_KEY", "DATABASE_URL"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    sys.modules.pop("elogim.app", None)
    import elogim.app as app_module

    return app_module


@pytest.fixture(autouse=True)
def _evict_app_module():
    yield
    # Any test here that re-imported elogim.app must not leave a
    # differently-configured copy cached for the next test file.
    sys.modules.pop("elogim.app", None)


def _is_admin(db, app_module):
    app_module.app.config["TESTING"] = True
    alice = get_or_create_user(db, "alice")
    with app_module.app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        # /advance is admin-gated and returns 403 for non-admins; a real
        # admin gets past the gate and fails later on its own merits.
        return c.post("/advance").status_code != 403


def test_blank_allowlist_still_means_everyone_when_running_locally(db, monkeypatch):
    """No SECRET_KEY and no DATABASE_URL: a dev box. Zero-config still works."""
    app_module = _fresh_app(monkeypatch)
    assert app_module.OPEN_ADMIN is True
    assert _is_admin(db, app_module) is True


def test_blank_allowlist_means_nobody_on_a_production_like_deploy(db, monkeypatch, caplog):
    """render.yaml declares ELOGIM_ADMIN_USERS with sync: false, so it can
    easily end up unset. That must not hand the whole family the buttons
    that reset other people's sign-in codes."""
    with caplog.at_level("WARNING"):
        app_module = _fresh_app(monkeypatch, SECRET_KEY="x" * 32)

    assert app_module.OPEN_ADMIN is False
    assert _is_admin(db, app_module) is False
    assert any("ELOGIM_ADMIN_USERS" in r.message for r in caplog.records)


def test_configured_allowlist_wins_in_both_environments(db, monkeypatch):
    app_module = _fresh_app(monkeypatch, SECRET_KEY="x" * 32, ELOGIM_ADMIN_USERS="Alice")
    assert app_module.OPEN_ADMIN is False
    assert _is_admin(db, app_module) is True


def test_non_admin_cannot_sync_a_specific_week(db, monkeypatch):
    app_module = _fresh_app(monkeypatch, SECRET_KEY="x" * 32, ELOGIM_ADMIN_USERS="someoneelse")
    app_module.app.config["TESTING"] = True
    alice = get_or_create_user(db, "alice")
    with app_module.app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        resp = c.post("/sync-week/-2")
    assert resp.status_code == 403
    assert db.execute("SELECT COUNT(*) AS c FROM games").fetchone()["c"] == 0


def test_a_card_leads_with_your_pick_not_the_model(client):
    """Cards used to print "ELO" five times each and never define it once.
    The model is now a labelled footnote under your own number, which is the
    card's headline -- and the term is explained in the panel above the slate."""
    client.post("/sync-week/1")
    body = client.get("/week/1").data.decode()

    # Raw 1500-scale ratings are off the cards; the sidebar still carries them,
    # which is where the explainer points.
    assert "ELO</div>" not in body
    assert "Power Rankings" in body

    # Your number leads each side of a card; the model gets one quiet line at
    # the foot, so a card names it once rather than beside every team.
    cards = body.count('class="game-card')
    assert cards > 0
    assert body.count('class="team-pick') == cards * 2
    assert body.count('class="model-line"') == cards

    # The slider is a bare control now -- it must not restate your percentage.
    assert "slider-pct" not in body

    # ...and the panel that says what any of it means.
    assert "How this works" in body
    assert "The model's number" in body
    assert "Why it matters:" in body


def test_an_untouched_card_does_not_look_like_a_coin_flip_pick(db, client):
    """The headline percentage is the slider's position, and an untouched
    slider sits at 50. Rendered in team colour that is indistinguishable from
    a deliberate 50/50 -- two very different things that both score 0 -- so it
    stays grey until a pick actually exists."""
    client.post("/sync-week/1")
    body = client.get("/week/1").data.decode()

    # Nothing picked yet: every headline number is marked as a placeholder.
    assert body.count('class="team-pick is-unset"') == 2
    assert body.count('class="team-pick"') == 0

    gid = db.execute(
        "SELECT id FROM games WHERE espn_id = ?", ("401800001",)
    ).fetchone()["id"]
    assert client.post(
        "/api/pick", json={"game_id": gid, "home_prob": 0.68}
    ).status_code == 200

    # Picked: both sides now carry the colour that marks a number as yours.
    # Match the attribute, not the bare word -- the slider script names the
    # class too, and would mask the markup regressing.
    body = client.get("/week/1").data.decode()
    assert 'class="team-pick is-unset"' not in body
    assert body.count('class="team-pick"') == 2


def test_the_page_renders_each_chrome_element_exactly_once(client):
    """A bad edit once left the header, the scoreboard and the explainer
    duplicated in the body. Every assertion here still passed, because they
    all check that a string is present -- none of them could see it twice."""
    client.post("/sync-week/1")
    body = client.get("/week/1").data.decode()

    for fragment, label in [
        ("<header", "header"),
        ("</header>", "header close"),
        ('class="scoreboard-banner"', "scoreboard"),
        ('class="scoring-info"', "explainer panel"),
        ('action="/logout"', "sign-out form"),
        ('class="week-nav"', "week nav"),
    ]:
        assert body.count(fragment) == 1, f"{label} rendered {body.count(fragment)}x"
