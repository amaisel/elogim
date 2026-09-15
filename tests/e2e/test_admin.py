"""Who gets the buttons that change everyone else's week.

tests/test_admin_gate.py proves the routes answer 403 to the wrong person.
This file is about the screen: an admin can actually drive the controls, and a
player who is not one is never shown them in the first place -- a 403 nobody
can trigger is a better outcome than a button that explains itself afterwards.

Forcing a non-empty ELOGIM_ADMIN_USERS means re-importing elogim.app, which
reads it once at import. Same trick, and same clean-up, as test_admin_gate.py.
"""

import sys

import pytest

from elogim.data import authenticate, get_db

from .conftest import ALEX, ALEX_CODE, SAM, SAM_CODE, sign_in


@pytest.fixture
def only_alex_is_admin(monkeypatch):
    """Requested before `slate`, so the server it starts is built from a
    freshly-imported module that has seen the allowlist."""
    monkeypatch.setenv("ELOGIM_ADMIN_USERS", ALEX)
    sys.modules.pop("elogim.app", None)
    yield
    # Evict again so later files import the default (open) configuration.
    sys.modules.pop("elogim.app", None)


def test_an_admin_can_add_a_player_from_the_page(page, slate):
    sign_in(page, slate)

    # The panel also holds a per-player "set code" form carrying a hidden
    # username, so the add form has to be named rather than the panel.
    form = page.locator('.players-panel form[action="/players/add"]')
    form.locator("input[name=username]").fill("Jordan")
    form.locator("input[name=code]").fill("4242")
    form.locator("button[type=submit]").click()

    page.wait_for_selector(".players-panel:has-text('Jordan')")

    conn = get_db()
    assert authenticate(conn, "Jordan", "4242")["username"] == "Jordan"
    conn.close()


def test_an_admin_can_add_a_game_to_the_week(page, slate):
    sign_in(page, slate)
    before = page.locator(".game-card").count()

    panel = page.locator(".actions-panel:has-text('Add Game')")
    panel.locator("select[name=away_team]").select_option("MIN")
    panel.locator("select[name=home_team]").select_option("CHI")
    panel.locator("button[type=submit]").click()

    page.wait_for_selector(f".game-card >> nth={before}")
    assert page.locator(".game-card").count() == before + 1
    assert "CHI" in page.locator(".main-grid").inner_text()


def test_an_admin_can_enter_a_score_by_hand(page, slate):
    """The fallback for a game ESPN does not carry -- every game in this
    fixture is manually added, so every open card offers it."""
    sign_in(page, slate)
    game = slate.open_ids[0]

    form = page.locator(f".game-card:has(#slider-{game}) .score-entry")
    form.locator("input[name=away_score]").fill("17")
    form.locator("input[name=home_score]").fill("24")
    form.locator("button[type=submit]").click()

    page.wait_for_selector(f".game-card:has-text('17 - 24')")
    conn = get_db()
    row = conn.execute(
        "SELECT home_score, away_score, completed FROM games WHERE id = ?", (game,)
    ).fetchone()
    conn.close()
    assert (row["home_score"], row["away_score"], bool(row["completed"])) == (24, 17, True)


def test_the_week_will_not_advance_over_games_that_have_not_been_played(page, slate):
    """Advancing past a live week would strand every pick in it ungraded, so
    advance_week refuses and names the number outstanding."""
    sign_in(page, slate)

    refusal = page.evaluate(
        """async () => {
            const res = await fetch('/advance', {method: 'POST'});
            return {status: res.status, body: await res.json()};
        }"""
    )
    assert refusal["status"] == 400
    assert "still incomplete" in refusal["body"]["error"]

    conn = get_db()
    week = conn.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()
    conn.close()
    assert week["value"] == "1", "the week moved on despite the refusal"


def test_a_finished_week_advances_to_the_next_one_with_games(page, slate):
    conn = get_db()
    conn.execute(
        "UPDATE games SET completed = 1, home_score = 21, away_score = 17 "
        "WHERE season = ? AND week = 1",
        (slate.season,),
    )
    # Somewhere to advance *to*: an empty next week is treated as "not synced
    # yet" rather than as the end of the season.
    conn.execute(
        "INSERT INTO games (season, week, home_team, away_team, season_type) "
        "VALUES (?, 2, 'MIN', 'CHI', 2)",
        (slate.season,),
    )
    conn.commit()
    conn.close()

    sign_in(page, slate)
    page.click("text=Advance to Next Week")
    page.wait_for_load_state("networkidle")

    conn = get_db()
    week = conn.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()
    conn.close()
    assert week["value"] == "2"


def test_a_player_who_is_not_an_admin_is_shown_none_of_it(only_alex_is_admin, page, slate):
    sign_in(page, slate, SAM, SAM_CODE)

    body = page.locator(".main-grid").inner_text().lower()
    assert "add game" not in body
    assert "advance to next week" not in body
    assert page.locator(".players-panel").count() == 0
    assert page.locator(".score-entry").count() == 0


def test_the_routes_refuse_a_non_admin_even_when_asked_directly(only_alex_is_admin, page, slate):
    """The buttons being absent is presentation; this is the actual gate."""
    sign_in(page, slate, SAM, SAM_CODE)

    result = page.evaluate(
        """async () => {
            const res = await fetch('/players/add', {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body: 'username=Sneak&code=9999'
            });
            return {status: res.status, body: await res.json()};
        }"""
    )
    assert result["status"] == 403
    assert result["body"] == {"error": "Admin only"}

    conn = get_db()
    count = conn.execute(
        "SELECT COUNT(*) AS c FROM users WHERE username = ?", ("Sneak",)
    ).fetchone()["c"]
    conn.close()
    assert count == 0


def test_an_admin_still_gets_the_controls_under_an_allowlist(only_alex_is_admin, page, slate):
    """The other half of the gate: naming an allowlist must not lock out the
    person on it."""
    sign_in(page, slate, ALEX, ALEX_CODE)

    assert page.locator(".players-panel").count() == 1
    # Lowercased before matching: the panel headings are uppercased in CSS.
    assert "add game" in page.locator(".main-grid").inner_text().lower()
