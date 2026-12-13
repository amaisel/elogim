"""Making a pick, and every way the pick can fail to stick.

This is the app's one real interaction and, until this file existed, the only
part of it under test was a single JavaScript function extracted with a regex
(tests/test_pick_display_live.py). The scoring maths and the lock rule are
covered server-side; what is checked here is the loop a player is actually
in -- move the control, see the numbers move, have the server agree, and come
back later to find it still there.

Waiting is always on the request, never on a sleep: the page debounces saves
by 300ms, and a test that sleeps past that is a test that gets slower and
flakier every time someone touches the timing.
"""

import pytest

from .conftest import ALEX, SAM, sign_in


def _slider(pg, game_id):
    return pg.locator(f"#slider-{game_id}")


def _set_by_tap(pg, game_id, fraction):
    """Tap the track at a fraction of its width, the way a thumb does."""
    slider = _slider(pg, game_id)
    slider.scroll_into_view_if_needed()
    box = slider.bounding_box()
    with pg.expect_response("**/api/pick") as saved:
        pg.touchscreen.tap(box["x"] + box["width"] * fraction, box["y"] + box["height"] / 2)
    return saved.value


def test_a_tap_anywhere_on_the_track_sets_the_pick(phone, slate):
    """iOS will not move a stepped range by tapping its track -- the thumb has
    to be caught and dragged. The page works around that with its own pointer
    handling, which only exists on touch, so this test is a phone."""
    sign_in(phone, slate)
    game = slate.open_ids[0]

    response = _set_by_tap(phone, game, 0.85)

    assert response.ok
    assert _slider(phone, game).input_value() == "85"
    assert phone.locator(f"#home-pct-{game}").inner_text() == "85%"
    assert phone.locator(f"#away-pct-{game}").inner_text() == "15%"


def test_the_headline_numbers_and_the_stakes_follow_the_control(phone, slate):
    """Both percentages, and what the pick is worth under either result, are
    recomputed in the browser as you drag -- the server is not asked."""
    sign_in(phone, slate)
    game = slate.open_ids[0]

    _set_by_tap(phone, game, 0.75)

    # 25 - 100 * p^2 for the away team winning, mirrored for the home team.
    assert phone.locator(f"#stakes-away-{game}").inner_text() == "-31.3"
    assert phone.locator(f"#stakes-home-{game}").inner_text() == "+18.8"


def test_a_pick_survives_a_reload(page, slate):
    """The proof that it reached the database rather than only the screen."""
    sign_in(page, slate)
    game = slate.open_ids[1]

    slider = _slider(page, game)
    slider.scroll_into_view_if_needed()
    with page.expect_response("**/api/pick"):
        slider.fill("30")

    page.reload()
    page.wait_for_selector(".game-card")
    assert _slider(page, game).input_value() == "30"
    assert page.locator(f"#home-pct-{game}").inner_text() == "30%"


def _edit_while_saving(page, game):
    held = []
    page.route("**/api/pick", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/pick"):
        _slider(page, game).fill("60")
    _slider(page, game).fill("80")
    return held[0]


@pytest.mark.parametrize("scenario", ["delayed", "dropped", "backgrounded"])
def test_an_old_save_cannot_overwrite_a_newer_pick(phone, slate, scenario):
    """Hold 60% on the wire while the player changes to 80% and moves on.
    Both a late write and a retry used to put 60% back after the 80% saved."""
    sign_in(phone, slate)
    game, other = slate.open_ids[:2]
    held = _edit_while_saving(phone, game)
    if scenario == "backgrounded":
        phone.evaluate("window.dispatchEvent(new Event('pagehide'))")

    # The next game must save independently. Its debounce also gives the
    # earlier edit time to come due while the first request is still held.
    with phone.expect_response(
        lambda r: r.url.endswith("/api/pick") and r.request.post_data_json["game_id"] == other
    ):
        _slider(phone, other).fill("25")

    with phone.expect_response("**/api/pick"):
        if scenario == "dropped":
            held.abort()
        else:
            held.continue_()
    phone.wait_for_function("document.querySelector('#pick-progress-count').textContent === '2/3'")
    phone.reload()
    assert _slider(phone, game).input_value() == "80"
    assert _slider(phone, other).input_value() == "25"


def test_an_old_success_cannot_confirm_a_failed_edit(page, slate):
    """The first pick sticks but the player must know the new one didn't."""
    sign_in(page, slate)
    game = slate.open_ids[0]
    held = _edit_while_saving(page, game)
    page.route("**/api/pick", lambda route: route.abort())
    held.continue_()
    page.wait_for_selector(".game-card.pick-unsaved")
    assert page.locator("#pick-progress-count").inner_text() == "0/3"
    assert _slider(page, game).input_value() == "80"
    page.reload()
    assert _slider(page, game).input_value() == "60"


def test_an_untouched_card_does_not_claim_a_coin_flip(page, slate):
    """A slider parked at 50 looks the same whether you called it a coin flip
    or never opened the card. Only one of those is a pick, so the placeholder
    is grey until you touch it."""
    sign_in(page, slate)
    game = slate.open_ids[2]

    assert "is-unset" in (page.locator(f"#home-pct-{game}").get_attribute("class") or "")

    slider = _slider(page, game)
    slider.scroll_into_view_if_needed()
    with page.expect_response("**/api/pick"):
        slider.fill("50")

    assert "is-unset" not in (page.locator(f"#home-pct-{game}").get_attribute("class") or "")


def test_a_dropped_save_is_retried_once_and_then_confessed(phone, slate):
    """Phone networks drop. A pick that never reached the server must not look
    like one that did -- the card says so, and stops saying so when a later
    save lands."""
    sign_in(phone, slate)
    game = slate.open_ids[0]

    attempts = []
    phone.route("**/api/pick", lambda route: (attempts.append(1), route.abort()))

    slider = _slider(phone, game)
    slider.scroll_into_view_if_needed()
    box = slider.bounding_box()
    phone.touchscreen.tap(box["x"] + box["width"] * 0.7, box["y"] + box["height"] / 2)
    phone.wait_for_selector(".game-card.pick-unsaved")

    assert len(attempts) == 2, f"expected one send and one retry, got {len(attempts)}"

    phone.unroute("**/api/pick")
    with phone.expect_response("**/api/pick"):
        phone.touchscreen.tap(box["x"] + box["width"] * 0.4, box["y"] + box["height"] / 2)
    phone.wait_for_selector(".game-card.pick-unsaved", state="detached")


def test_backgrounding_the_phone_mid_debounce_still_saves(phone, slate):
    """The 300ms debounce is a window in which a backgrounded tab may never run
    its timer. The page flushes on pagehide/visibilitychange with keepalive; if
    that ever regresses, a pick made just before the screen locks is lost."""
    sign_in(phone, slate)
    game = slate.open_ids[1]

    slider = _slider(phone, game)
    slider.scroll_into_view_if_needed()
    # Set the value without letting the debounce fire: dispatch input only, so
    # submitProb is queued but its timer has not elapsed.
    phone.evaluate(
        """(id) => {
            const s = document.getElementById('slider-' + id);
            s.value = 90;
            s.dispatchEvent(new Event('input', {bubbles: true}));
            s.dispatchEvent(new Event('change', {bubbles: true}));
        }""",
        game,
    )
    with phone.expect_response("**/api/pick") as flushed:
        phone.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert flushed.value.ok

    phone.reload()
    phone.wait_for_selector(".game-card")
    assert _slider(phone, game).input_value() == "90"


def test_a_locked_game_offers_no_way_to_change_your_mind(page, slate):
    """Past kickoff the control is gone, not merely ignored: the card renders
    a disabled track showing the pick you got in."""
    sign_in(page, slate)

    locked = page.locator(f".game-card:has(#slider-row-{slate.locked_id})")
    assert locked.count() == 0, "a locked game still rendered a live slider row"

    card = page.locator(".game-card.locked")
    assert card.count() == 1
    assert card.locator("input[type=range]").is_disabled()
    assert "LOCKED" in card.locator(".game-kickoff").inner_text()


def test_the_server_refuses_a_pick_on_a_locked_game(page, slate):
    """Belt and braces: the control is gone from the page, so anyone sending
    one is bypassing it deliberately."""
    sign_in(page, slate)

    result = page.evaluate(
        """async ([id]) => {
            const res = await fetch('/api/pick', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({game_id: id, home_prob: 0.99})
            });
            return {status: res.status, body: await res.json()};
        }""",
        [slate.locked_id],
    )
    assert result["status"] == 400
    assert "locked" in result["body"]["error"].lower()


def test_everyones_picks_appear_only_once_the_game_is_locked(page, slate):
    """Before kickoff they would be a leak; after it they are the point."""
    sign_in(page, slate)

    locked_card = page.locator(".game-card.locked")
    revealed = locked_card.locator(".all-picks").inner_text()
    assert ALEX in revealed and SAM in revealed

    open_card = page.locator(f".game-card:has(#slider-{slate.open_ids[0]})")
    assert open_card.locator(".all-picks").count() == 0


def test_a_finished_game_shows_the_result_the_pick_and_the_points(page, slate):
    """DAL beat CLE 27-20 and Alex had the home team at 80%, which is
    25 - 100 * (0.8 - 1)^2 = +21.0.

    The score reads away-then-home, matching the "CLE @ DAL" the rest of the
    card is arranged around."""
    sign_in(page, slate)

    card = page.locator(".game-card.completed")
    assert card.locator(".game-score").inner_text() == "20 - 27"
    assert "DAL" in card.locator(".pick-badge.correct").inner_text()
    assert card.locator(".points-badge").inner_text() == "+21.0 pts"


@pytest.mark.parametrize("value,expected", [("0", "0%"), ("100", "100%"), ("50", "50%")])
def test_the_control_reaches_its_ends(page, slate, value, expected):
    """0 and 100 are the all-in picks that score +25 or -75, so they have to be
    reachable -- an off-by-one in the track maths would quietly cap them."""
    sign_in(page, slate)
    game = slate.open_ids[0]

    slider = _slider(page, game)
    slider.scroll_into_view_if_needed()
    with page.expect_response("**/api/pick"):
        slider.fill(value)

    assert page.locator(f"#home-pct-{game}").inner_text() == expected
