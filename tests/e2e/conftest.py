"""A real server, a real browser, and a slate to play against.

Everything under tests/e2e drives the app the way a player does: over HTTP, in
Chromium, with the JavaScript running. That is the half of the app the rest of
the suite cannot reach -- the pick slider, the save-and-retry, the guarded
refresh, the sync button's catch-up loop -- and all of it is invisible to a
Flask test client.

Two rules this package lives by:

1. **It skips, it never reddens.** No Playwright or no browser on the machine
   means every test here is skipped, so `pytest tests/` on a bare checkout (and
   in the engine matrix in CI, which installs neither) stays green and means
   the same thing it always did.
2. **Nothing is pinned to the wall clock.** Kickoffs are offsets from now.
   A fixture with a literal date passes until that date goes by and then fails
   forever, which is exactly how tests/test_thursday_ux.py came to have two
   permanently red tests.
"""

import os
import socket
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - depends on what is installed
    sync_playwright = None

# Ignore the whole package rather than skipping inside it: a conftest that
# raises Skipped at import time is a collection ERROR, not a skip, and would
# turn `pytest tests/` red on any machine without the e2e extra installed.
collect_ignore_glob = [] if sync_playwright else ["test_*.py"]

import elogim.data as data
from elogim.data import (
    add_game,
    create_player,
    get_db,
    init_db,
    make_pick,
    set_setting,
)

# Where a `playwright install` puts browsers in this container. Falling back to
# a scan means the suite runs both here and on a CI box that installed its own.
BROWSERS_ROOT = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")


def _bundled_chromium() -> str | None:
    """A Chromium on disk that Playwright did not install for itself.

    `playwright install` and the pip package have to agree on a build number;
    when they do not, the default launch fails with a path that does not
    exist. Any working chrome binary under the browsers root will do for us.
    """
    if not BROWSERS_ROOT:
        return None
    candidates = sorted(Path(BROWSERS_ROOT).glob("chromium-*/chrome-linux/chrome"))
    return str(candidates[-1]) if candidates else None


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as pw:
        try:
            launched = pw.chromium.launch(args=["--no-sandbox"])
        except Exception:
            fallback = _bundled_chromium()
            if fallback is None:
                pytest.skip("no Chromium available (run: playwright install chromium)")
            launched = pw.chromium.launch(executable_path=fallback, args=["--no-sandbox"])
        yield launched
        launched.close()


@dataclass
class Slate:
    """The seeded world a test plays in: where the app is, and what is in it."""

    base: str
    season: int
    open_ids: list[int] = field(default_factory=list)
    locked_id: int | None = None
    final_id: int | None = None

    def url(self, path: str = "/") -> str:
        return self.base + path


# Who is on the roster. ALEX is the player every test signs in as unless it
# says otherwise; SAM exists so "everyone's picks" and the leaderboard have
# someone else to show.
ALEX, ALEX_CODE = "Alex", "1234"
SAM, SAM_CODE = "Sam", "2345"
RILEY, RILEY_CODE = "Riley", "3456"


@pytest.fixture
def espn(monkeypatch):
    """A stand-in for ESPN, so no test here touches the network.

    Hands back a dict the test can rewrite: `weeks` maps an internal week
    number to the games that week should return, and `calls` records what was
    asked for. See tests/test_sync_catchup.py, which stubs the same two entry
    points.
    """
    import elogim.espn as espn_module

    state = {"weeks": {}, "calls": [], "current": (datetime.now(timezone.utc).year, 1, 2)}

    def fake_fetch(season, week, season_type=2, timeout=15):
        state["calls"].append((season, week, season_type))
        return list(state["weeks"].get(week, []))

    monkeypatch.setattr(espn_module, "fetch_week", fake_fetch)
    monkeypatch.setattr(espn_module, "get_current_nfl_week", lambda timeout=10: state["current"])
    return state


@pytest.fixture
def slate(tmp_path, monkeypatch, espn):
    """A week with one of everything, served by a real HTTP server.

    SQLite only, deliberately: these tests are about the browser, and the
    engine matrix in CI already runs every server-side behaviour against
    PostgreSQL. Each request opens its own connection (see data.get_db), so
    the server thread and the test's own queries do not share one.
    """
    monkeypatch.setattr(data, "DATABASE_URL", "")
    monkeypatch.setattr(data, "DB_PATH", tmp_path / "e2e.db")
    init_db()

    conn = get_db()
    for name, code in [(ALEX, ALEX_CODE), (SAM, SAM_CODE), (RILEY, RILEY_CODE)]:
        create_player(conn, name, code)

    season = datetime.now(timezone.utc).year
    now = datetime.now(timezone.utc)

    def schedule(home, away, kickoff):
        gid = add_game(conn, season, 1, home, away)
        conn.execute(
            "UPDATE games SET kickoff = ? WHERE id = ?",
            (kickoff.isoformat().replace("+00:00", "Z"), gid),
        )
        return gid

    built = Slate(base="", season=season)
    built.open_ids = [
        schedule("KC", "BAL", now + timedelta(days=2)),
        schedule("PHI", "GB", now + timedelta(days=3)),
        schedule("SF", "NYJ", now + timedelta(days=3, hours=3)),
    ]
    # These two need picks on them before they can be pushed into the past:
    # make_pick refuses a locked game, which is the rule under test elsewhere.
    built.locked_id = schedule("DET", "LAR", now + timedelta(days=4))
    built.final_id = schedule("DAL", "CLE", now + timedelta(days=4))

    alex = conn.execute("SELECT id FROM users WHERE username = ?", (ALEX,)).fetchone()["id"]
    sam = conn.execute("SELECT id FROM users WHERE username = ?", (SAM,)).fetchone()["id"]
    make_pick(conn, alex, built.locked_id, 0.61)
    make_pick(conn, sam, built.locked_id, 0.44)
    make_pick(conn, alex, built.final_id, 0.80)
    make_pick(conn, sam, built.final_id, 0.35)

    conn.execute(
        "UPDATE games SET kickoff = ? WHERE id = ?",
        ((now - timedelta(hours=2)).isoformat().replace("+00:00", "Z"), built.locked_id),
    )
    conn.execute(
        "UPDATE games SET kickoff = ?, home_score = 27, away_score = 20, completed = 1 "
        "WHERE id = ?",
        ((now - timedelta(days=2)).isoformat().replace("+00:00", "Z"), built.final_id),
    )
    set_setting(conn, "current_season", str(season))
    set_setting(conn, "current_week", "1")
    conn.commit()
    conn.close()

    from werkzeug.serving import make_server

    from elogim.app import app

    app.config["TESTING"] = True
    # Port 0: the OS picks a free one, so parallel runs cannot collide.
    server = make_server("127.0.0.1", 0, app, threaded=True)
    built.base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _wait_until_listening(server.server_port)

    yield built

    server.shutdown()
    thread.join(timeout=5)


def _wait_until_listening(port: int, attempts: int = 50) -> None:
    for _ in range(attempts):
        with socket.socket() as probe:
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                return
    raise RuntimeError(f"e2e server never came up on {port}")


def _context(browser, **kwargs):
    """A context per test. The pane switch remembers itself in sessionStorage,
    so a shared one would carry that into the next test."""
    return browser.new_context(**kwargs)


@pytest.fixture
def page(browser):
    ctx = _context(browser, viewport={"width": 1280, "height": 900})
    pg = ctx.new_page()
    # The webfont CDN is not reachable from every runner, and a page waiting on
    # it is a page timing out for a reason that has nothing to do with the test.
    ctx.route("**://fonts.googleapis.com/**", lambda route: route.abort())
    ctx.route("**://fonts.gstatic.com/**", lambda route: route.abort())
    yield pg
    ctx.close()


@pytest.fixture
def phone(browser):
    ctx = _context(
        browser,
        viewport={"width": 390, "height": 844},
        device_scale_factor=2,
        is_mobile=True,
        has_touch=True,
    )
    ctx.route("**://fonts.googleapis.com/**", lambda route: route.abort())
    ctx.route("**://fonts.gstatic.com/**", lambda route: route.abort())
    pg = ctx.new_page()
    yield pg
    ctx.close()


def sign_in(pg, slate, name=ALEX, code=ALEX_CODE):
    """Through the front door: type your name, key in the code. ?switch, so a
    browser that already remembers a player still gets the name field."""
    pg.goto(slate.url("/login?switch"))
    pg.fill("input[name=username]", name)
    pg.fill("input[name=code]", code)
    pg.click("button[type=submit]")
    pg.wait_for_selector(".game-card")
    return pg
