"""What the phone layout depends on, expressed as things that can break.

The mobile pass moved work the template used to do into the stylesheet -- the
slider track is painted from custom properties now, not from an inline
gradient -- and added chrome (a pane switch, a manifest) that has to render
exactly once. Both are invisible to the eye in a passing page and obvious in a
broken one, so they are pinned here.

Kickoffs are relative to now, not a fixed date: a slate that quietly locks
itself six months after the fixture was written stops testing the thing the
test names.
"""

import json
import os
import re
import tomllib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import elogim.data as data
from elogim.data import add_game, get_db, get_or_create_user, init_db, set_setting

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "elogim" / "static"
TEMPLATES = ROOT / "elogim" / "templates"

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["game_live", "picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]


@pytest.fixture
def db(tmp_path, monkeypatch):
    if TEST_DATABASE_URL:
        monkeypatch.setattr(data, "DATABASE_URL", TEST_DATABASE_URL)
        conn = get_db()
        for table in ALL_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
        conn.commit()
        conn.close()
    else:
        monkeypatch.setattr(data, "DATABASE_URL", "")
        monkeypatch.setattr(data, "DB_PATH", tmp_path / "test.db")
    init_db()
    conn = get_db()
    yield conn
    conn.close()


@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    season = datetime.now(timezone.utc).year
    kickoff = datetime.now(timezone.utc) + timedelta(days=3)
    for home, away in [("KC", "BAL"), ("WAS", "TB")]:
        gid = add_game(db, season, 1, home, away)
        db.execute(
            "UPDATE games SET kickoff = ? WHERE id = ?",
            (kickoff.isoformat().replace("+00:00", "Z"), gid),
        )
    set_setting(db, "current_season", str(season))
    set_setting(db, "current_week", "1")
    db.commit()

    alice = get_or_create_user(db, "alice")
    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess["user_id"] = alice["id"]
        yield c


def _slate(client) -> str:
    return client.get("/week/1").data.decode()


def test_the_slider_track_is_painted_from_the_value_not_frozen_into_the_markup(client):
    """The track used to carry an inline gradient with fixed 30%/70% stops, so
    it looked identical at 5% and 95%. The stylesheet paints it from
    --thumb-mix now, which means the markup must still deliver that -- and must
    not reintroduce a background that would sit on top of it."""
    body = _slate(client)
    sliders = re.findall(r"<input type=\"range\".*?>", body, re.S)
    assert sliders, "no slider rendered -- has the fixture locked its own games?"
    for slider in sliders:
        assert "--thumb-mix:" in slider, "the track has nothing to paint itself from"
        assert "background:" not in slider, "an inline background would freeze the track again"


def test_a_slider_says_the_pick_out_loud(client):
    """A bare range announces "65", which is half of what the number means."""
    body = _slate(client)
    assert 'aria-valuetext="BAL 50%, KC 50%"' in body


def test_the_phone_chrome_renders_exactly_once(client):
    """The pane switch shows and hides the two columns that are already on the
    page. A second copy of either -- or of the week strip it shares a bar with
    -- would be a second thing to keep in step."""
    body = _slate(client)
    for fragment, label in [
        ('class="sticky-bar"', "sticky bar"),
        ('class="pane-tabs"', "pane switch"),
        ('id="pane-picks"', "picks pane"),
        ('id="pane-standings"', "standings pane"),
        ('class="week-nav"', "week nav"),
    ]:
        assert body.count(fragment) == 1, f"{label} rendered {body.count(fragment)}x"


def test_the_progress_chip_counts_only_games_you_can_still_pick(client, db):
    """Locked and completed games are not work outstanding, so they are not in
    the denominator -- "2/16 picked" on a slate that is half over would read as
    fourteen jobs to do."""
    body = _slate(client)
    assert 'data-open="2">0/2' in body
    assert body.count('data-unpicked="1"') == 2

    season = datetime.now(timezone.utc).year
    gid = db.execute(
        "SELECT id FROM games WHERE season = ? AND home_team = 'KC'", (season,)
    ).fetchone()["id"]
    assert client.post("/api/pick", json={"game_id": gid, "home_prob": 0.7}).status_code == 200

    body = _slate(client)
    assert 'data-open="2">1/2' in body
    assert body.count('data-unpicked="1"') == 1


def test_a_team_name_can_shed_its_city_on_a_narrow_screen(client):
    """The crest directly above carries the city's abbreviation, so a phone too
    narrow for "Jacksonville Jaguars" drops to the nickname rather than
    breaking a word down the middle. The stylesheet needs the two halves to be
    separately addressable to do that."""
    body = _slate(client)
    assert '<span class="team-city">Kansas City</span> <span class="team-nick">Chiefs</span>' in body


@pytest.mark.parametrize("page", ["index.html", "login.html"])
def test_every_page_can_be_added_to_a_home_screen(page):
    head = (TEMPLATES / page).read_text()
    # theme-color is twice on purpose: one per colour scheme, so the browser
    # chrome matches the page instead of staying light behind a dark one.
    for tag, expected in [
        ('rel="manifest"', 1),
        ('rel="apple-touch-icon"', 1),
        ('name="theme-color"', 2),
        ('media="(prefers-color-scheme: dark)"', 1),
        ("viewport-fit=cover", 1),
    ]:
        assert head.count(tag) == expected, (
            f"{tag} appears {head.count(tag)}x in {page}, expected {expected}"
        )


def test_the_pane_switch_announces_as_two_views(client):
    """It shows and hides two panes, so it is a tablist -- not two toggle
    buttons, which is what aria-pressed would have announced."""
    body = _slate(client)

    assert 'role="tablist"' in body
    assert body.count('role="tab"') == 2
    assert body.count('role="tabpanel"') == 2
    assert 'aria-controls="pane-picks"' in body
    assert 'aria-labelledby="tab-picks"' in body

    # aria-pressed would contradict aria-selected on the same control -- but
    # only on the tabs. Elsewhere it is right: the hide-finished control is a
    # real toggle, so the check is scoped to the tablist rather than the page.
    tablist = re.search(r'<nav class="pane-tabs".*?</nav>', body, re.S)
    assert tablist, "the pane switch is not where this test thinks it is"
    assert "aria-pressed" not in tablist.group(0)


def test_the_toast_is_announced_not_only_shown():
    """It is the only confirmation that a pick reached the server. Without a
    live region a screen-reader user gets silence and no way to tell a saved
    pick from a lost one."""
    script = (TEMPLATES / "index.html").read_text()

    assert "'role', 'status'" in script
    assert "'aria-live', 'polite'" in script


def test_the_jump_respects_a_request_for_less_motion():
    """The stylesheet drops every transition under prefers-reduced-motion
    (style.css). A jump that then flings the page down the slate breaks the
    same promise in JavaScript."""
    script = (TEMPLATES / "index.html").read_text()

    assert "prefers-reduced-motion" in script
    assert "behavior: calm ? 'auto' : 'smooth'" in script


def test_the_manifest_names_icons_that_exist():
    manifest = json.loads((STATIC / "manifest.webmanifest").read_text())
    assert manifest["icons"], "a manifest with no icons is not installable"
    for icon in manifest["icons"]:
        assert (STATIC / icon["src"]).exists(), f"{icon['src']} is named but missing"
    assert (STATIC / "icons" / "apple-touch-icon.png").exists()


def test_the_new_static_files_ship_in_the_package():
    """Dockerfile and render.yaml both `pip install .`, so anything not matched
    by package-data works in dev and 404s in production."""
    patterns = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["setuptools"][
        "package-data"
    ]["elogim"]
    package = ROOT / "elogim"
    shipped = {p for pattern in patterns for p in package.glob(pattern)}
    for required in [
        package / "static" / "manifest.webmanifest",
        package / "static" / "icons" / "icon-192.png",
        package / "static" / "icons" / "apple-touch-icon.png",
    ]:
        assert required in shipped, f"{required.name} is not covered by package-data"
