"""Shared test configuration.

`elogim.app` reads SECRET_KEY, DATABASE_URL and ELOGIM_ADMIN_USERS from the
environment at import time, and derives OPEN_ADMIN from whether the first two
are set — the heuristic that keeps zero-config local play open while defaulting
production closed.

That makes the suite sensitive to the ambient shell: a developer who has
followed DEPLOY.md and exported SECRET_KEY would see a batch of spurious 403
failures in tests that assume admin access. Strip those three variables for the
whole session so a test run means the same thing in every shell.

TEST_DATABASE_URL is deliberately NOT stripped — that is how the suite is
pointed at PostgreSQL instead of SQLite.

tests/test_admin_gate.py is unaffected: it sets ELOGIM_ADMIN_USERS explicitly
and re-imports elogim.app, rather than relying on inheriting the variable.
"""

import pytest

_ENV_VARS_THAT_CHANGE_ADMIN_BEHAVIOUR = (
    "SECRET_KEY",
    "DATABASE_URL",
    "ELOGIM_ADMIN_USERS",
)


@pytest.fixture(scope="session", autouse=True)
def isolate_ambient_environment():
    mp = pytest.MonkeyPatch()
    for var in _ENV_VARS_THAT_CHANGE_ADMIN_BEHAVIOUR:
        mp.delenv(var, raising=False)
    yield
    mp.undo()


@pytest.fixture(autouse=True)
def no_live_espn(request, monkeypatch):
    """Keep the suite off the network.

    Rendering any page runs app.py::_maybe_sync, which calls
    get_current_nfl_week to catch the app up after a spin-down. Nothing
    stubbed it, so page tests were quietly making live ESPN requests: six
    seconds of retry backoff each when ESPN answered 403, and a suite whose
    result depended on ESPN's mood. _maybe_sync swallows the failure, so this
    never showed up as anything but slowness.

    Fails loudly rather than returning a plausible week. A test that means to
    exercise the sync path should say which week it is testing, and several
    already do -- their own monkeypatch.setattr wins over this, because
    function-scoped fixtures apply in order and theirs runs inside the test.

    Opt out with @pytest.mark.live_espn for a contract test that really does
    want ESPN (see tests/test_espn_contract.py, which is opt-in already).
    """
    if "live_espn" in request.keywords:
        return

    import elogim.espn as espn

    def _refuse(*a, **kw):
        raise espn.EspnUnavailable(
            "live ESPN call from a test -- stub get_current_nfl_week/fetch_week, "
            "or mark the test with @pytest.mark.live_espn"
        )

    monkeypatch.setattr(espn, "get_current_nfl_week", _refuse)


@pytest.fixture(autouse=True)
def forget_quiet_sync_state():
    """The quiet poller and the resting /sync keep in-process state (see
    elogim/tasks.py::_needs_db). Left over from one test, it lets the next
    test's page load or cron ping skip the sync it came to exercise."""
    import sys

    import elogim.tasks as tasks

    tasks._reset_poll_state()
    yield
    tasks._reset_poll_state()
    app_mod = sys.modules.get("elogim.app")
    if app_mod is not None:
        app_mod._last_full_cron_sync = None


@pytest.fixture(autouse=True)
def forget_signin_rate_limit():
    """The per-IP sign-in limit is in-process state, and every test client
    signs in from the same address: without this, wrong codes in one test
    would block the next test's sign-in."""
    from elogim import ratelimit

    ratelimit.reset()
    yield
    ratelimit.reset()
