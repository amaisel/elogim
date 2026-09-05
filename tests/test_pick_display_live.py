"""The "Your Pick" line has to move with the slider.

It was server-rendered and never updated, so dragging the slider changed the
percentages at either end while the line below them kept naming the old team
and confidence -- the two contradicted each other until a page reload.

The team it names is decided client-side, so the tie-break has to agree with
make_pick exactly or the text names a different team than the one stored.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parent.parent / "elogim" / "templates" / "index.html"


def _slider_js() -> str:
    html = TEMPLATE.read_text()
    match = re.search(
        r"function updateSliderDisplay\(gameId\) \{.*?\n        \}", html, re.S
    )
    assert match, "updateSliderDisplay not found -- did the template change?"
    return match.group(0)


def test_the_pick_line_is_addressable_by_the_slider_script():
    """The template and the script have to agree on the id and the data
    attributes, or the script silently does nothing."""
    html = TEMPLATE.read_text()
    assert 'id="your-pick-{{ game.id }}"' in html
    assert 'data-home="{{ game.home_team }}"' in html
    assert 'data-away="{{ game.away_team }}"' in html

    js = _slider_js()
    assert "your-pick-" in js
    assert "dataset.home" in js and "dataset.away" in js

    # The server renders this line too, until the first drag replaces it. A
    # wording change applied to only one of them shows up as the text shifting
    # under the reader the moment they touch the slider.
    assert "Your pick: {{ game.user_pick }}" in html
    assert "'Your pick: '" in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node not available")
@pytest.mark.parametrize("home_val", [0, 1, 33, 49, 50, 51, 67, 99, 100])
def test_the_displayed_team_matches_what_make_pick_would_store(home_val):
    from elogim.data import make_pick  # noqa: F401  (documents the source of truth)

    js = _slider_js()
    harness = f"""
    const els = {{}};
    const mk = (id) => (els[id] = els[id] || {{
        textContent: '', dataset: {{home: 'KC', away: 'BAL'}},
        style: {{setProperty: () => {{}}}}, value: '{home_val}',
        classList: {{ removed: [], remove(c) {{ this.removed.push(c); }} }},
    }});
    // Stand in for every element the function reaches for, so a missing stub
    // cannot masquerade as the behaviour under test.
    global.document = {{ getElementById: (id) => mk(id) }};
    function fmtPts(p) {{ return String(p); }}
    {js}
    updateSliderDisplay(1);
    console.log(els['your-pick-1'].textContent);
    // Dragging is what turns the slider's default into a pick, so both
    // headline numbers must lose their placeholder marking.
    console.log(els['away-pct-1'].classList.removed.join(',')
                + '|' + els['home-pct-1'].classList.removed.join(','));
    """
    out = subprocess.run(
        ["node", "-e", harness], capture_output=True, text=True, check=True
    ).stdout.strip()
    pick_line, unset = out.splitlines()

    # The server's rule, from make_pick: home team at exactly 0.5 and above.
    home_prob = home_val / 100.0
    expected_team = "KC" if home_prob >= 0.5 else "BAL"

    # The confidence is not repeated here: it is the headline number on the
    # card. Only the team belongs on this line, and it must be the stored one.
    assert pick_line == f"Your pick: {expected_team}"
    assert unset == "is-unset|is-unset"
