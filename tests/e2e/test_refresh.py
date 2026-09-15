"""The page reloads itself, and must not do it at a bad moment.

Live scores go stale, so an open slate reloads every 60 seconds. That timer
runs while a thumb is on a slider and while a save is still in flight, which
is how a reload turns into a lost pick. The guard is the whole reason the
reload is allowed to exist, so it is tested rather than trusted.

Time is driven with Playwright's clock rather than waited out: a test that
actually sleeps 60 seconds is a test nobody runs.
"""

from .conftest import sign_in


def _install_clock_and_sign_in(pg, slate):
    """The clock has to be installed before the page's timers are created.

    Reloads are counted on the test side, via load events: any counter kept
    inside the page would be destroyed by the very navigation it is counting.
    The list is returned already primed with the sign-in navigations, so tests
    compare against its length rather than emptiness.
    """
    loads = []
    pg.on("load", lambda _: loads.append(1))
    pg.clock.install()
    sign_in(pg, slate)
    return loads


def _settle(pg):
    """Give a reload that is going to happen the chance to happen."""
    pg.wait_for_timeout(500)


def test_an_idle_visible_page_refreshes_itself(page, slate):
    loads = _install_clock_and_sign_in(page, slate)
    before = len(loads)

    # Past the 60s interval and the 30s quiet period in one jump.
    page.clock.fast_forward("02:00")
    _settle(page)

    assert len(loads) > before, "an idle slate never refreshed, so scores would go stale"


def test_a_page_nobody_is_looking_at_does_not_refresh(page, slate):
    """A backgrounded tab reloading is pure waste: nobody sees the new scores,
    and on a phone it is somebody's data."""
    loads = _install_clock_and_sign_in(page, slate)
    before = len(loads)

    page.evaluate(
        """() => {
            Object.defineProperty(document, 'hidden', {value: true, configurable: true});
            Object.defineProperty(document, 'visibilityState',
                                  {value: 'hidden', configurable: true});
        }"""
    )
    page.clock.fast_forward("05:00")
    _settle(page)

    assert len(loads) == before, "a hidden tab reloaded anyway"


def test_a_pick_in_flight_holds_the_refresh_off(page, slate):
    """The worst case the guard exists for: a reload landing between the
    slider moving and the server agreeing."""
    loads = _install_clock_and_sign_in(page, slate)
    game = slate.open_ids[0]
    before = len(loads)

    # Hold the save open so there is genuinely something outstanding.
    page.route("**/api/pick", lambda route: None)

    slider = page.locator(f"#slider-{game}")
    slider.scroll_into_view_if_needed()
    slider.fill("77")
    page.clock.fast_forward("05:00")
    _settle(page)

    assert len(loads) == before, "the page reloaded with a pick still unsaved"
