"""Signing in, and the three ways it can go wrong.

The data layer's rules -- hashes, the attempt counter, the 15-minute lockout,
the session epoch -- are covered in tests/test_auth.py and
tests/test_session_security.py. What is only checkable here is whether the
player is ever *told* any of it: a lockout the screen does not mention is a
player staring at a code they know is right.
"""

from elogim.data import MAX_FAILED_ATTEMPTS, get_db, set_user_code

from .conftest import ALEX, ALEX_CODE, RILEY, SAM, sign_in


def test_tapping_your_name_and_keying_the_code_reaches_the_slate(page, slate):
    page.goto(slate.url("/login"))
    assert page.locator(".player-picker").is_visible()

    page.click(f"text={ALEX}")
    # Compared case-insensitively: the heading is uppercased in CSS, and a
    # test should not fail because someone changed text-transform.
    assert "hi, alex" in page.locator(".login-card h2").inner_text().lower()

    page.fill("input[name=code]", ALEX_CODE)
    page.click("button[type=submit]")

    page.wait_for_selector(".game-card")
    assert ALEX in page.locator(".topbar-right").inner_text()


def test_a_wrong_code_says_so_and_keeps_you_out(page, slate):
    page.goto(slate.url("/login"))
    page.click(f"text={ALEX}")
    page.fill("input[name=code]", "0000")
    page.click("button[type=submit]")

    assert page.locator(".login-error").is_visible()
    assert "Wrong code" in page.locator(".login-error").inner_text()
    assert page.locator(".game-card").count() == 0


def test_the_lockout_is_announced_rather_than_just_enforced(page, slate):
    """Silently refusing a correct code is indistinguishable from the code
    being wrong, which is how a locked-out player ends up asking an admin to
    reset a code that was never the problem."""
    for _ in range(MAX_FAILED_ATTEMPTS):
        page.goto(slate.url("/login"))
        page.click(f"text={ALEX}")
        page.fill("input[name=code]", "0000")
        page.click("button[type=submit]")

    # Now the *right* code, which must be refused with an explanation.
    page.goto(slate.url("/login"))
    page.click(f"text={ALEX}")
    page.fill("input[name=code]", ALEX_CODE)
    page.click("button[type=submit]")

    error = page.locator(".login-error").inner_text()
    assert "Too many" in error
    assert "minutes" in error, f"a lockout that does not say for how long: {error!r}"


def test_a_player_with_no_code_is_not_offered_on_the_picker(page, slate):
    """A tappable name that cannot be signed in to is a dead end. list_players
    marks them has_code=False and login.html filters on it."""
    conn = get_db()
    riley = conn.execute("SELECT id FROM users WHERE username = ?", (RILEY,)).fetchone()["id"]
    conn.execute("UPDATE users SET pin_hash = NULL WHERE id = ?", (riley,))
    conn.commit()
    conn.close()

    page.goto(slate.url("/login"))
    names = page.locator(".player-picker").inner_text()
    assert ALEX in names and SAM in names
    assert RILEY not in names


def test_not_you_goes_back_to_the_picker(page, slate):
    page.goto(slate.url("/login"))
    page.click(f"text={ALEX}")
    page.click("text=Not Alex?")
    assert page.locator(".player-picker").is_visible()


def test_switch_player_ends_the_session(page, slate):
    sign_in(page, slate)
    page.click("text=Switch player")
    page.wait_for_selector(".player-picker")

    # And the slate is genuinely behind the gate again, not just navigated away.
    page.goto(slate.url("/week/1"))
    assert page.locator(".player-picker").is_visible()


def test_changing_your_own_code_signs_your_other_devices_out(page, slate):
    """set_user_code bumps session_epoch, and before_request treats a session
    minted under the old one as signed out. The screen has to act on that."""
    sign_in(page, slate)

    conn = get_db()
    alex = conn.execute("SELECT id FROM users WHERE username = ?", (ALEX,)).fetchone()["id"]
    set_user_code(conn, alex, "9999")
    conn.close()

    page.goto(slate.url("/week/1"))
    assert page.locator(".player-picker").is_visible(), "a stale session still had the slate"
