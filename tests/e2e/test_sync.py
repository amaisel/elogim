"""The Sync button, which is a loop in the browser rather than one request.

The server drains a bounded number of missing weeks per call and reports how
many are left (tests/test_sync_catchup.py covers that end). The browser's job
is to keep asking until it says none, show the backlog while it does, and stop
rather than spin if the server never drains. None of that was under test.
"""

from datetime import datetime, timedelta, timezone

from .conftest import sign_in


def _espn_game(espn_id, home, away, days_out):
    kickoff = datetime.now(timezone.utc) + timedelta(days=days_out)
    return {
        "espn_id": espn_id,
        "home_team": home,
        "away_team": away,
        "home_score": None,
        "away_score": None,
        "kickoff": kickoff.strftime("%Y-%m-%dT%H:%MZ"),
        "status": "STATUS_SCHEDULED",
        "neutral": False,
        "season_type": 2,
    }


def test_a_backlog_is_counted_down_on_the_button(page, slate, espn):
    """A sync that silently does nothing for thirty seconds is
    indistinguishable from one that has failed, so the button says how many
    weeks are left while it works through them.

    Every response is held open until this test releases it, which is what
    makes the assertions deterministic: while the loop is parked on its next
    request, the button's text is settled and cannot be raced. Watching the
    labels go past instead -- with a MutationObserver, or by polling -- failed
    about one run in three, because the loop ends by reloading the page and a
    pending observer callback dies with the document.
    """
    sign_in(page, slate)

    held = []
    page.route("**/sync", lambda route: held.append(route))

    def wait_for_request(n):
        for _ in range(100):
            if len(held) >= n:
                return
            page.wait_for_timeout(50)
        raise AssertionError(f"the catch-up loop stopped after {len(held)} of {n} requests")

    def release(index, remaining):
        held[index].fulfill(
            status=200,
            content_type="application/json",
            body='{"ok": true, "remaining": %d}' % remaining,
        )

    page.locator("#sync-btn").click()
    wait_for_request(1)
    assert page.locator("#sync-btn").is_disabled(), "a button you can press twice mid-sync"

    # Each release sets the label, and the arrival of the next request proves
    # the loop has moved on -- so the text read between them is settled.
    release(0, 3)
    wait_for_request(2)
    assert "3 weeks left" in page.locator("#sync-btn").inner_text()

    release(1, 1)
    wait_for_request(3)
    assert "1 weeks left" in page.locator("#sync-btn").inner_text()

    # Nothing left: the loop stops asking and reloads onto the fresh slate.
    release(2, 0)
    page.wait_for_selector(".game-card")
    assert page.locator("#sync-btn").inner_text() == "Sync ESPN"


def test_a_real_sync_pulls_the_missing_weeks_into_the_nav(page, slate, espn):
    """The whole point of the loop: come back to a slate that has the games."""
    espn["current"] = (slate.season, 3, 2)
    espn["weeks"] = {
        2: [_espn_game("401900002", "NYG", "WAS", 5)],
        3: [_espn_game("401900003", "MIA", "BUF", 6)],
    }
    sign_in(page, slate)

    assert page.locator('.week-nav a[href="/week/2"]').count() == 0

    page.locator("#sync-btn").click()
    page.wait_for_selector('.week-nav a[href="/week/2"]')

    assert espn["calls"], "the sync never reached ESPN"
    page.click('.week-nav a[href="/week/2"]')
    page.wait_for_selector(".game-card")
    assert "WAS" in page.locator(".main-grid").inner_text()


def test_a_server_that_never_drains_does_not_spin_forever(page, slate, espn):
    """The loop has a hard stop. Without one, a server that keeps reporting a
    backlog would keep a phone in a tight fetch loop indefinitely."""
    sign_in(page, slate)

    calls = []
    page.route(
        "**/sync",
        lambda route: (
            calls.append(1),
            route.fulfill(
                status=200,
                content_type="application/json",
                body='{"ok": true, "remaining": 5}',
            ),
        ),
    )

    page.locator("#sync-btn").click()
    page.wait_for_timeout(3000)

    assert calls, "the button never called /sync"
    assert len(calls) <= 12, f"the catch-up loop ran away: {len(calls)} calls"


def test_a_failed_sync_says_so_and_gives_the_button_back(page, slate, espn):
    """A dead button after a failed sync leaves the only recovery as a reload."""
    sign_in(page, slate)

    page.route(
        "**/sync",
        lambda route: route.fulfill(
            status=500,
            content_type="application/json",
            body='{"error": "ESPN said no"}',
        ),
    )

    page.locator("#sync-btn").click()
    page.wait_for_selector("#toast.show.error")

    assert "ESPN said no" in page.locator("#toast").inner_text()
    assert page.locator("#sync-btn").is_enabled()
    assert page.locator("#sync-btn").inner_text() == "Sync ESPN"
