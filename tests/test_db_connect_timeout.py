"""A Postgres connect must not be able to wait forever.

libpq's default is an unbounded wait. Neon's free tier scales to zero after a
few idle minutes, so the first connection after a quiet spell is always against
a resuming database -- and if it never resumes, the calling thread is pinned
with nothing to end it. With eight gunicorn threads that is eight hangs from
losing the whole process, and the caller on the other end is an external cron
that gives up after 30 seconds regardless.

These pin the kwargs rather than open a socket: the point is which timeout the
connect is asked for, which is exactly what went unsaid before.
"""

import pytest

import elogim.data as data


@pytest.fixture
def pg(monkeypatch):
    """Point the module at a Postgres URL, as a deploy would."""

    def _set(url: str, timeout: int = 10):
        monkeypatch.setattr(data, "DATABASE_URL", url)
        monkeypatch.setattr(data, "DB_CONNECT_TIMEOUT", timeout)
        return data._pg_connect_kwargs()

    return _set


BASE = "postgresql://u:p@db.neon.tech/elogim"


def test_a_plain_url_gets_a_bounded_connect(pg):
    assert pg(BASE) == {"connect_timeout": 10}


def test_the_bound_is_configurable(pg):
    assert pg(BASE, timeout=3) == {"connect_timeout": 3}


def test_zero_restores_the_old_unbounded_wait(pg):
    """An escape hatch, so a deploy that needs libpq's default can have it."""
    assert pg(BASE, timeout=0) == {}


def test_a_negative_value_is_not_passed_through(pg):
    """libpq would reject it; drop it rather than fail every connection."""
    assert pg(BASE, timeout=-1) == {}


@pytest.mark.parametrize(
    "url",
    [
        f"{BASE}?connect_timeout=30",
        f"{BASE}?sslmode=require&connect_timeout=30",
        f"{BASE}?connect_timeout=30&sslmode=require",
    ],
)
def test_a_timeout_already_in_the_url_wins(pg, url):
    """Overriding it would silently discard a deliberate choice."""
    assert pg(url) == {}


@pytest.mark.parametrize(
    "url",
    [
        f"{BASE}?options=-c%20statement_timeout%3D5000",
        f"{BASE}?sslmode=require",
        "postgresql://u:p@connect_timeout.example/elogim",
    ],
)
def test_a_url_that_merely_resembles_one_does_not(pg, url):
    """The guard matches a real query parameter, not the substring anywhere --
    a host that happens to contain the word must still get a bound."""
    assert pg(url) == {"connect_timeout": 10}


def test_sqlite_is_untouched(monkeypatch):
    """SQLite is a local file; there is no connect to time out, and the
    Postgres branch never runs."""
    monkeypatch.setattr(data, "DATABASE_URL", "")
    assert not data.is_postgres()
