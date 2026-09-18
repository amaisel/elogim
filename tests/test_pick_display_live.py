"""What the slider script still owns, and the tie-break it used to guard.

The card used to carry a "Your Pick: KC 90%" line that JavaScript rewrote as
you dragged; server-rendered and never updated, it sat there contradicting the
percentages above it. The line is gone now -- the coloured number over each
team says the same thing -- so what is left to check is that the placeholder it
replaced disappears on the first drag, and that the >= 0.5 tie-break it used to
display is still the one make_pick stores.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import elogim.data as data
from elogim.data import add_game, get_db, get_or_create_user, init_db, make_pick

TEMPLATE = Path(__file__).resolve().parent.parent / "elogim" / "templates" / "index.html"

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


def _slider_js() -> str:
    html = TEMPLATE.read_text()
    match = re.search(
        r"function updateSliderDisplay\(gameId\) \{.*?\n        \}", html, re.S
    )
    assert match, "updateSliderDisplay not found -- did the template change?"
    return match.group(0)


def test_the_placeholder_is_addressable_by_the_slider_script():
    """The template and the script have to agree on the id, or the script
    silently does nothing and "No pick yet" outlives the pick."""
    html = TEMPLATE.read_text()
    assert 'id="your-pick-{{ game.id }}"' in html
    assert "No pick yet" in html
    assert "your-pick-" in _slider_js()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("home_val", [0, 1, 33, 49, 50, 51, 67, 99, 100])
def test_dragging_clears_the_placeholder_and_marks_both_numbers_as_yours(home_val):
    js = _slider_js()
    harness = f"""
    const els = {{}};
    const mk = (id) => (els[id] = els[id] || {{
        textContent: 'No pick yet', style: {{setProperty: () => {{}}}},
        value: '{home_val}',
        classList: {{ removed: [], remove(c) {{ this.removed.push(c); }} }},
    }});
    // Stand in for every element the function reaches for, so a missing stub
    // cannot masquerade as the behaviour under test.
    global.document = {{ getElementById: (id) => mk(id) }};
    function fmtPts(p) {{ return String(p); }}
    {js}
    updateSliderDisplay(1);
    console.log(JSON.stringify(els['your-pick-1'].textContent));
    console.log(els['away-pct-1'].textContent + ' ' + els['home-pct-1'].textContent);
    console.log(els['away-pct-1'].classList.removed.join(',')
                + '|' + els['home-pct-1'].classList.removed.join(','));
    """
    placeholder, pcts, unset = subprocess.run(
        ["node", "-e", harness], capture_output=True, text=True, check=True
    ).stdout.strip().splitlines()

    assert placeholder == '""', "dragging must clear 'No pick yet'"
    assert pcts == f"{100 - home_val}% {home_val}%"
    assert unset == "is-unset|is-unset"


@pytest.mark.parametrize(
    "home_prob, expected",
    [(0.0, "LV"), (0.49, "LV"), (0.5, "HOU"), (0.51, "HOU"), (1.0, "HOU")],
)
def test_make_pick_gives_the_home_team_an_exact_coin_flip(db, home_prob, expected):
    """The card no longer prints which team a probability picks, so this rule
    is only visible in the standings now -- and it decides a W or an L for
    every pick sitting exactly on 0.5."""
    user = get_or_create_user(db, "tiebreak")
    game_id = add_game(db, 2026, 1, "HOU", "LV")
    make_pick(db, user["id"], game_id, home_prob)

    row = db.execute(
        "SELECT picked_team FROM picks WHERE user_id = ? AND game_id = ?",
        (user["id"], game_id),
    ).fetchone()
    assert row["picked_team"] == expected
