"""Two people, one slate.

The scoring is per-player and the reveal is per-game, and both are easy to get
subtly wrong in a way one browser can never show: a pick saved against the
wrong session, a leaderboard that sums everyone together, a reveal that leaks
before kickoff. So this file runs two signed-in players at once.
"""

from elogim.data import get_db

from .conftest import ALEX, ALEX_CODE, SAM, SAM_CODE, sign_in


def _open_as(browser, slate, name, code):
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.route("**://fonts.g*/**", lambda route: route.abort())
    pg = ctx.new_page()
    sign_in(pg, slate, name, code)
    return ctx, pg


def test_two_players_picking_the_same_game_keep_their_own_numbers(browser, slate):
    """Both sessions are live at once, which is the case a single-browser test
    cannot reach: one cookie jar can never prove the pick landed against the
    right user."""
    alex_ctx, alex = _open_as(browser, slate, ALEX, ALEX_CODE)
    sam_ctx, sam = _open_as(browser, slate, SAM, SAM_CODE)
    game = slate.open_ids[0]

    try:
        for pg, value in ((alex, "80"), (sam, "25")):
            slider = pg.locator(f"#slider-{game}")
            slider.scroll_into_view_if_needed()
            with pg.expect_response("**/api/pick"):
                slider.fill(value)

        # Each screen still shows its own player's number, not the other's.
        alex.reload()
        alex.wait_for_selector(".game-card")
        sam.reload()
        sam.wait_for_selector(".game-card")
        assert alex.locator(f"#slider-{game}").input_value() == "80"
        assert sam.locator(f"#slider-{game}").input_value() == "25"

        conn = get_db()
        rows = conn.execute(
            """SELECT u.username, p.home_prob FROM picks p
               JOIN users u ON u.id = p.user_id
               WHERE p.game_id = ? ORDER BY u.username""",
            (game,),
        ).fetchall()
        conn.close()
        assert [(r["username"], round(r["home_prob"], 2)) for r in rows] == [
            (ALEX, 0.8),
            (SAM, 0.25),
        ]
    finally:
        alex_ctx.close()
        sam_ctx.close()


def test_an_open_game_never_shows_you_what_anyone_else_picked(browser, slate):
    """Before kickoff this would not be a leak so much as the end of the game."""
    alex_ctx, alex = _open_as(browser, slate, ALEX, ALEX_CODE)
    sam_ctx, sam = _open_as(browser, slate, SAM, SAM_CODE)
    game = slate.open_ids[1]

    try:
        slider = sam.locator(f"#slider-{game}")
        slider.scroll_into_view_if_needed()
        with sam.expect_response("**/api/pick"):
            slider.fill("90")

        alex.reload()
        alex.wait_for_selector(".game-card")
        card = alex.locator(f".game-card:has(#slider-{game})")
        assert card.locator(".all-picks").count() == 0
        assert SAM not in card.inner_text()
    finally:
        alex_ctx.close()
        sam_ctx.close()


def test_each_player_sees_the_same_standings_with_their_own_row_marked(browser, slate):
    """One leaderboard, two readings of it."""
    alex_ctx, alex = _open_as(browser, slate, ALEX, ALEX_CODE)
    sam_ctx, sam = _open_as(browser, slate, SAM, SAM_CODE)

    try:
        for pg in (alex, sam):
            order = pg.locator(".leaderboard-table tbody tr td:nth-child(2)").all_inner_texts()
            assert order[0].startswith(ALEX), order

        assert "me" in (
            alex.locator(f".leaderboard-table tbody tr:has-text('{ALEX}')").get_attribute("class")
            or ""
        )
        assert "me" in (
            sam.locator(f".leaderboard-table tbody tr:has-text('{SAM}')").get_attribute("class")
            or ""
        )
    finally:
        alex_ctx.close()
        sam_ctx.close()
