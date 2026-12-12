"""Signing in, and the three ways it can go wrong.

The data layer's rules -- hashes, the attempt counter, the 15-minute lockout,
the session epoch -- are covered in tests/test_auth.py and
tests/test_session_security.py. What is only checkable here is whether the
player is ever *told* any of it: a lockout the screen does not mention is a
player staring at a code they know is right.
"""

from elogim.data import MAX_FAILED_ATTEMPTS, get_db, set_user_code

from .conftest import ALEX, ALEX_CODE, sign_in


def _try(page, slate, name, code):
    page.goto(slate.url("/login?switch"))
    page.fill("input[name=username]", name)
    page.fill("input[name=code]", code)
    page.click("button[type=submit]")


def test_typing_your_name_and_code_reaches_the_slate(page, slate):
    page.goto(slate.url("/login"))
    assert page.locator("input[name=username]").is_visible()
    assert ALEX not in page.locator(".login-card").inner_text(), "the roster stays private"

    _try(page, slate, ALEX, ALEX_CODE)
    page.wait_for_selector(".game-card")
    assert ALEX in page.locator(".topbar-right").inner_text()


def test_a_wrong_code_says_so_and_keeps_you_out(page, slate):
    _try(page, slate, ALEX, "0000")

    assert page.locator(".login-error").is_visible()
    assert "don't match" in page.locator(".login-error").inner_text()
    assert page.locator(".game-card").count() == 0


def test_the_lockout_is_announced_rather_than_just_enforced(page, slate):
    """Silently refusing a correct code is indistinguishable from the code
    being wrong, which is how a locked-out player ends up asking an admin to
    reset a code that was never the problem. (This browser has never signed
    in as Alex, so it is a stranger to the lockout.)"""
    for _ in range(MAX_FAILED_ATTEMPTS):
        _try(page, slate, ALEX, "0000")

    # Now the *right* code, which must be refused with an explanation.
    _try(page, slate, ALEX, ALEX_CODE)

    error = page.locator(".login-error").inner_text()
    assert "Too many" in error
    assert "minutes" in error, f"a lockout that does not say for how long: {error!r}"


def test_a_returning_phone_only_asks_for_the_code(page, slate):
    sign_in(page, slate)
    page.click("text=Switch player")
    page.wait_for_selector(".login-card")
    assert "hi, alex" in page.locator(".login-card h2").inner_text().lower()
    assert page.locator("input[name=username][type=text]").count() == 0

    page.click("text=Not Alex?")
    assert page.locator("input[name=username]").is_visible()


def test_switch_player_ends_the_session(page, slate):
    sign_in(page, slate)
    page.click("text=Switch player")
    page.wait_for_selector(".login-card")

    # And the slate is genuinely behind the gate again, not just navigated away.
    page.goto(slate.url("/week/1"))
    assert page.locator(".login-card").is_visible()


def test_changing_your_own_code_signs_your_other_devices_out(page, slate):
    """set_user_code bumps session_epoch, and before_request treats a session
    minted under the old one as signed out. The screen has to act on that."""
    sign_in(page, slate)

    conn = get_db()
    alex = conn.execute("SELECT id FROM users WHERE username = ?", (ALEX,)).fetchone()["id"]
    set_user_code(conn, alex, "9999")
    conn.close()

    page.goto(slate.url("/week/1"))
    assert page.locator(".login-card").is_visible(), "a stale session still had the slate"
