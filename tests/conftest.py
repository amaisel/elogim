"""Shared test configuration.

`elogim.app` reads SECRET_KEY, DATABASE_URL and ELOGIM_ADMIN_USERS from the
environment at import time, and derives OPEN_ADMIN from whether the first two
are set — the heuristic that keeps zero-config local play open while defaulting
production closed.

That makes the suite sensitive to the ambient shell: a developer who has
followed DEPLOY.md and exported SECRET_KEY would see a batch of spurious 403
failures in tests that assume admin access. Strip those three variables for the
whole session so a test run means the same thing in every shell. SMTP_PASSWORD
is stripped too so a local app-password never sends real mail from pytest.

TEST_DATABASE_URL is deliberately NOT stripped — that is how the suite is
pointed at PostgreSQL instead of SQLite.

tests/test_admin_gate.py is unaffected: it sets ELOGIM_ADMIN_USERS explicitly
and re-imports elogim.app, rather than relying on inheriting the variable.
"""

import pytest

_ENV_VARS_STRIPPED_FOR_TESTS = (
    "SECRET_KEY",
    "DATABASE_URL",
    "ELOGIM_ADMIN_USERS",
    "SMTP_PASSWORD",
    "SMTP_USERNAME",
    "BREVO_API_KEY",
    "BREVO_FROM",
    "GMAIL_WEBHOOK_URL",
    "GMAIL_WEBHOOK_SECRET",
)


@pytest.fixture(scope="session", autouse=True)
def isolate_ambient_environment():
    mp = pytest.MonkeyPatch()
    for var in _ENV_VARS_STRIPPED_FOR_TESTS:
        mp.delenv(var, raising=False)
    yield
    mp.undo()
