"""The phone, which is how this game is actually played.

tests/test_mobile_ux.py pins the markup the phone layout needs. This is the
behaviour on top of it: the pane switch, the strip that stays put, the counter
that knows what is left to do, and the one thing no unit test can check --
that nothing spills off the side of the screen.
"""

import pytest

from .conftest import sign_in


def test_the_slate_and_the_standings_are_one_tap_apart(phone, slate):
    """On a phone the sidebar stacks under sixteen full-height cards, which is
    a long way to scroll to see whether you are winning."""
    sign_in(phone, slate)

    assert phone.locator("#pane-picks").is_visible()
    assert phone.locator("#pane-standings").is_hidden()

    phone.click(".pane-tab[data-pane=standings]")
    assert phone.locator("#pane-standings").is_visible()
    assert phone.locator("#pane-picks").is_hidden()
    assert phone.locator(".leaderboard-table").is_visible()

    phone.click(".pane-tab[data-pane=picks]")
    assert phone.locator("#pane-picks").is_visible()


def test_the_chosen_pane_survives_the_pages_own_reload(phone, slate):
    """The slate reloads itself every minute. Being thrown back to the picks
    while reading the standings would make the tab useless."""
    sign_in(phone, slate)
    phone.click(".pane-tab[data-pane=standings]")

    phone.reload()
    # Attached, not visible: the cards are in the page but the standings pane
    # is the one on screen, which is the whole point of the test.
    phone.wait_for_selector(".game-card", state="attached")
    phone.wait_for_selector(".pane-tab[data-pane=standings].active")

    assert phone.locator("#pane-standings").is_visible()
    assert phone.locator("#pane-picks").is_hidden()


def test_the_switch_is_operable_from_the_keyboard(phone, slate):
    """role="tablist" is a keyboard contract, not just a label: arrows move
    between tabs and selection follows. Declaring the roles without this --
    which is what the first version of this switch did -- promises a screen
    reader something the keyboard then refuses to do."""
    sign_in(phone, slate)

    phone.focus("#tab-picks")
    phone.keyboard.press("ArrowRight")

    assert phone.evaluate("document.activeElement.id") == "tab-standings"
    assert phone.locator("#tab-standings").get_attribute("aria-selected") == "true"
    assert phone.locator("#pane-standings").is_visible()

    phone.keyboard.press("ArrowLeft")
    assert phone.evaluate("document.activeElement.id") == "tab-picks"
    assert phone.locator("#pane-picks").is_visible()

    # Wraps, and Home/End work, which is the rest of the contract.
    phone.keyboard.press("ArrowLeft")
    assert phone.evaluate("document.activeElement.id") == "tab-standings"
    phone.keyboard.press("Home")
    assert phone.evaluate("document.activeElement.id") == "tab-picks"
    phone.keyboard.press("End")
    assert phone.evaluate("document.activeElement.id") == "tab-standings"


def test_tab_steps_over_the_switch_rather_than_through_it(phone, slate):
    """Roving tabindex: only the selected tab is in the tab order, so Tab
    reaches the switch once and the arrows do the rest."""
    sign_in(phone, slate)

    assert phone.locator("#tab-picks").get_attribute("tabindex") == "0"
    assert phone.locator("#tab-standings").get_attribute("tabindex") == "-1"

    phone.click(".pane-tab[data-pane=standings]")
    assert phone.locator("#tab-picks").get_attribute("tabindex") == "-1"
    assert phone.locator("#tab-standings").get_attribute("tabindex") == "0"


def test_the_week_strip_stays_on_screen_while_you_scroll(phone, slate):
    """Changing week from twelve cards down should not mean scrolling back up."""
    sign_in(phone, slate)
    bar = phone.locator(".sticky-bar")
    # It starts where it sits in the flow, below the header and scoreboard.
    assert bar.bounding_box()["y"] > 100

    phone.evaluate("window.scrollTo(0, 1200)")
    phone.wait_for_timeout(200)

    assert phone.evaluate("window.scrollY") > 400, "the page did not actually scroll"
    assert bar.bounding_box()["y"] == pytest.approx(0, abs=2), "the strip scrolled away"
    assert bar.locator(".week-nav a.active").is_visible()


def test_the_counter_tracks_what_is_left_and_jumps_to_it(phone, slate):
    """Three open games, none picked. The counter is the only thing on the
    page that knows which card you have not called yet."""
    sign_in(phone, slate)

    assert phone.locator("#pick-progress-count").inner_text() == "0/3"

    phone.click("#pick-progress")
    phone.wait_for_timeout(400)
    first_open = phone.locator(".game-card[data-unpicked]").first
    box = first_open.bounding_box()
    assert 0 < box["y"] < 844, "the jump did not bring an unpicked card into view"

    slider = phone.locator(f"#slider-{slate.open_ids[0]}")
    slider.scroll_into_view_if_needed()
    with phone.expect_response("**/api/pick"):
        slider.fill("70")

    assert phone.locator("#pick-progress-count").inner_text() == "1/3"
    assert phone.locator(".game-card[data-unpicked]").count() == 2


def test_the_jump_does_not_animate_for_someone_who_asked_it_not_to(browser, slate):
    """The stylesheet drops every transition under prefers-reduced-motion, so
    a jump that smooth-scrolls anyway breaks the same promise in JavaScript.
    Asserted by behaviour: under the preference the destination is reached in
    one frame, where a smooth scroll would still be travelling."""
    ctx = browser.new_context(
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        reduced_motion="reduce",
    )
    ctx.route("**://fonts.g*/**", lambda route: route.abort())
    pg = ctx.new_page()
    try:
        sign_in(pg, slate)
        target = pg.locator(".game-card[data-unpicked]").first

        pg.click("#pick-progress")
        # One frame, not the ~300ms a smooth scroll would take.
        pg.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

        box = target.bounding_box()
        assert 0 < box["y"] < 844, f"the jump had not arrived: y={box['y']}"
    finally:
        ctx.close()


def test_a_finished_slate_says_so_rather_than_pointing_at_nothing(phone, slate):
    sign_in(phone, slate)
    for game in slate.open_ids:
        slider = phone.locator(f"#slider-{game}")
        slider.scroll_into_view_if_needed()
        with phone.expect_response("**/api/pick"):
            slider.fill("60")

    assert phone.locator("#pick-progress-count").inner_text() == "3/3"
    phone.click("#pick-progress")
    phone.wait_for_selector("#toast.show")
    assert "Every open game is picked" in phone.locator("#toast").inner_text()


@pytest.mark.parametrize("width", [320, 375, 390, 414])
def test_nothing_spills_off_the_side_of_the_screen(phone, slate, width):
    """A page that scrolls sideways on a phone is broken in a way that is
    invisible to every other kind of test."""
    sign_in(phone, slate)
    phone.set_viewport_size({"width": width, "height": 800})
    phone.wait_for_timeout(150)

    overflow = phone.evaluate(
        "document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow == 0, f"{overflow}px of horizontal scroll at {width}px wide"


def test_the_kickoff_is_shown_in_the_readers_own_timezone(browser, slate):
    """Kickoffs are stored and rendered in UTC, then rewritten client-side. A
    family spread across zones each has to see their own clock."""
    contexts = {}
    for zone in ("America/Los_Angeles", "Europe/London"):
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, timezone_id=zone)
        ctx.route("**://fonts.g*/**", lambda route: route.abort())
        pg = ctx.new_page()
        sign_in(pg, slate)
        contexts[zone] = pg.locator(".kickoff-time").first.inner_text()
        ctx.close()

    assert contexts["America/Los_Angeles"] != contexts["Europe/London"], (
        f"both zones rendered the same kickoff: {contexts}"
    )
    assert "UTC" not in contexts["Europe/London"], "the server's UTC label was never replaced"
