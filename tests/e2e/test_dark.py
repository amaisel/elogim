"""Dark mode, measured rather than admired.

The dark palette was written by hand and checked by looking at it, which is
exactly the method that ships a 2.9:1 grey nobody can read at night. These
tests compute real contrast ratios out of the rendered page, so a colour that
fails is a number rather than an opinion.

The thresholds are WCAG AA: 4.5:1 for body text, 3:1 for large text (>= 24px,
or >= 18.66px bold) and for the non-text boundaries that carry meaning. Where
something falls short the palette is wrong -- lowering the threshold here
would only be a way of not knowing.
"""

import pytest

from .conftest import ALEX, ALEX_CODE, sign_in

# Relative luminance and contrast, straight from the WCAG definition, run
# inside the page so the values are the ones actually painted -- after
# color-mix, after opacity, after the cascade.
CONTRAST_JS = r"""
(selector) => {
    const el = document.querySelector(selector);
    if (!el) return null;

    // Two formats come back: rgb() with 0-255 channels, and color(srgb ...)
    // with 0-1 channels, which is what every color-mix() resolves to. Reading
    // the second as though it were the first makes every mixed colour measure
    // as near-black -- which is how this helper first "found" four failures
    // that were entirely its own.
    const parse = (c) => {
        const n = (c.match(/[\d.]+(?=[\s,)\/])|[\d.]+$/g) || []).map(Number);
        return c.startsWith('color(') ? n.map((v, i) => (i < 3 ? v * 255 : v)) : n;
    };
    const lum = ([r, g, b]) => {
        const f = [r, g, b].map((v) => {
            v /= 255;
            return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
        });
        return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2];
    };

    // What the text is really sitting on. Backgrounds are not opaque just
    // because they are set: the badges use color-mix(..., transparent), so a
    // 12%-alpha green has to be composited over the card beneath rather than
    // read at face value -- taking it literally scored green-on-green at 1:1.
    const behind = (node) => {
        const layers = [];
        for (let n = node; n; n = n.parentElement) {
            const bg = parse(getComputedStyle(n).backgroundColor);
            const alpha = bg.length > 3 ? bg[3] : 1;
            if (alpha > 0) layers.push({rgb: bg.slice(0, 3), alpha});
            if (alpha === 1) break;
        }
        // Bottom-up, so each translucent layer lands on what is already there.
        let base = [255, 255, 255];
        for (const layer of layers.reverse()) {
            base = layer.rgb.map((c, i) => c * layer.alpha + base[i] * (1 - layer.alpha));
        }
        return base;
    };

    const style = getComputedStyle(el);
    const fg = parse(style.color).slice(0, 3);
    const bg = behind(el);

    // Any inherited opacity fades the text toward its ground, so fold it in --
    // this is what made the losing side unreadable before it was raised.
    let alpha = 1;
    for (let n = el; n; n = n.parentElement) alpha *= Number(getComputedStyle(n).opacity);
    const mixed = fg.map((c, i) => c * alpha + bg[i] * (1 - alpha));

    const [a, b] = [lum(mixed), lum(bg)].sort((x, y) => y - x);
    const size = parseFloat(style.fontSize);
    const bold = Number(style.fontWeight) >= 700;
    return {
        ratio: Math.round(((a + 0.05) / (b + 0.05)) * 100) / 100,
        large: size >= 24 || (size >= 18.66 && bold),
        text: el.textContent.trim().slice(0, 24),
    };
}
"""


def _contrast(pg, selector):
    found = pg.evaluate(CONTRAST_JS, selector)
    assert found is not None, f"nothing matched {selector}"
    return found


def _assert_readable(pg, selector, floor=None):
    found = _contrast(pg, selector)
    needed = floor if floor is not None else (3.0 if found["large"] else 4.5)
    assert found["ratio"] >= needed, (
        f"{selector} ({found['text']!r}) has {found['ratio']}:1, needs {needed}:1"
    )
    return found


def _dark(browser, slate, width=390, name=ALEX, code=ALEX_CODE):
    ctx = browser.new_context(
        viewport={"width": width, "height": 900},
        color_scheme="dark",
        is_mobile=width < 768,
        has_touch=width < 768,
    )
    ctx.route("**://fonts.g*/**", lambda route: route.abort())
    pg = ctx.new_page()
    sign_in(pg, slate, name, code)
    return ctx, pg


# Every pair that carries meaning on a card or in the tables. The team colours
# are the interesting ones: they arrive from the template as raw brand hexes
# and are lifted by --team-lift, so this is the check on that mechanism.
READABLE = [
    ".team-pick",
    ".team-name",
    ".game-score",
    ".model-line",
    ".game-kickoff",
    ".stakes-item",
    ".pick-badge",
    ".points-badge",
    ".score-item .label",
    ".score-item .value",
    ".leaderboard-table td",
    ".leaderboard-table th",
    ".week-pts",
    ".season-pts",
    ".rank-num",
    ".pick-progress",
    ".pane-tab.active",
    ".week-nav a.active",
    ".btn-secondary",
    ".section-title",
]


@pytest.mark.parametrize("selector", READABLE)
def test_every_meaningful_pair_is_readable_in_the_dark(browser, slate, selector):
    ctx, pg = _dark(browser, slate)
    try:
        _assert_readable(pg, selector)
    finally:
        ctx.close()


def test_the_losing_side_is_dimmed_not_erased(browser, slate):
    """It is faded with opacity, which on a light page means "toward white"
    and on a dark one means "toward invisible". The dark block raises it; this
    is the number that says by how much."""
    ctx, pg = _dark(browser, slate)
    try:
        found = _assert_readable(pg, ".team-side.loser .team-name", floor=3.0)
        # Still visibly a loser: it must not come back so far that it reads as
        # the winner's equal.
        assert found["ratio"] < 12, "the losing side is no longer dimmed at all"
    finally:
        ctx.close()


def test_the_unsaved_marker_is_visible_against_a_dark_card(browser, slate):
    """Gold on white and gold on near-black are different propositions, and
    this marker is the only sign a pick did not reach the server."""
    ctx, pg = _dark(browser, slate)
    try:
        game = slate.open_ids[0]
        pg.route("**/api/pick", lambda route: route.abort())
        slider = pg.locator(f"#slider-{game}")
        slider.scroll_into_view_if_needed()
        slider.fill("70")
        pg.wait_for_selector(".game-card.pick-unsaved")

        found = pg.evaluate(
            r"""() => {
                const card = document.querySelector('.game-card.pick-unsaved');
                const parse = (c) => {
                    const n = (c.match(/[\d.]+(?=[\s,)\/])|[\d.]+$/g) || []).map(Number);
                    return c.startsWith('color(') ? n.map((v, i) => (i < 3 ? v * 255 : v)) : n;
                };
                const lum = ([r, g, b]) => {
                    const f = [r, g, b].map((v) => {
                        v /= 255;
                        return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
                    });
                    return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2];
                };
                // The marker is an inset box-shadow, so its colour comes from
                // the shadow rather than any border property.
                const shadow = getComputedStyle(card).boxShadow;
                const ring = parse(shadow).slice(0, 3);
                const bg = parse(getComputedStyle(card).backgroundColor).slice(0, 3);
                const [a, b] = [lum(ring), lum(bg)].sort((x, y) => y - x);
                return Math.round(((a + 0.05) / (b + 0.05)) * 100) / 100;
            }"""
        )
        assert found >= 3.0, f"the unsaved ring is {found}:1 against the card"
    finally:
        ctx.close()


def test_the_toast_can_be_read_in_the_dark(browser, slate):
    """It inverts -- an --ink fill with --on-ink text -- so it is the pair
    most likely to break if those two ever stop being opposites."""
    ctx, pg = _dark(browser, slate)
    try:
        game = slate.open_ids[0]
        slider = pg.locator(f"#slider-{game}")
        slider.scroll_into_view_if_needed()
        with pg.expect_response("**/api/pick"):
            slider.fill("60")
        pg.wait_for_selector("#toast.show")
        # It fades in over 0.2s, and measuring the moment the class lands reads
        # an opacity of 0 -- a 1:1 ratio that says nothing about the colours.
        pg.wait_for_function(
            "() => getComputedStyle(document.getElementById('toast')).opacity === '1'"
        )

        _assert_readable(pg, "#toast")
    finally:
        ctx.close()


def test_the_states_nobody_looked_at_are_readable(browser, slate):
    """The empty state, the bye row and the expanded explainer were never
    rendered dark while the palette was being written."""
    ctx, pg = _dark(browser, slate)
    try:
        pg.click(".scoring-info summary")
        _assert_readable(pg, ".scoring-info p")
        _assert_readable(pg, ".scoring-info h3")

        pg.goto(slate.url("/week/5"))
        pg.wait_for_selector(".empty-state")
        _assert_readable(pg, ".empty-state p")
    finally:
        ctx.close()


def test_the_sign_in_screen_is_readable_in_the_dark(browser, slate):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, color_scheme="dark")
    ctx.route("**://fonts.g*/**", lambda route: route.abort())
    pg = ctx.new_page()
    try:
        pg.goto(slate.url("/login"))
        _assert_readable(pg, ".login-card h2")
        _assert_readable(pg, ".login-hint")
        _assert_readable(pg, ".login-card input[name=username]")

        # And the error, which is red text and has to clear the dark card.
        pg.fill("input[name=username]", ALEX)
        pg.fill("input[name=code]", "0000")
        pg.click("button[type=submit]")
        pg.wait_for_selector(".login-error")
        _assert_readable(pg, ".login-error")
    finally:
        ctx.close()


def test_the_desktop_layout_holds_up_in_the_dark(browser, slate):
    """Dark mode was written and judged entirely at phone width. The desktop
    layout has different surfaces -- the sidebar tables, the admin panels --
    and had never been rendered in it."""
    ctx, pg = _dark(browser, slate, width=1280)
    try:
        for selector in [".leaderboard-table td", ".ratings-table td", ".team-pick",
                         ".actions-panel h3", ".players-panel input", ".section-title"]:
            _assert_readable(pg, selector)
    finally:
        ctx.close()


def test_light_mode_leaves_a_team_colour_exactly_as_it_arrived(page, slate):
    """--team-lift is 0% in light, which must be the identity: the whole claim
    that dark mode cannot disturb the light theme rests on it."""
    sign_in(page, slate)

    painted = page.evaluate(
        r"""() => {
            // A picked card, so the colour is the team's and not the
            // placeholder grey an untouched one wears.
            const pick = document.querySelector('.game-card.completed .team-pick');
            const cs = getComputedStyle(pick);
            const parse = (c) => {
                const n = (c.match(/[\d.]+(?=[\s,)\/])|[\d.]+$/g) || []).map(Number);
                return c.startsWith('color(') ? n.map((v, i) => (i < 3 ? v * 255 : v)) : n;
            };
            return {
                raw: cs.getPropertyValue('--pick-color').trim(),
                shown: parse(cs.color).slice(0, 3).map((v) => Math.round(v)),
            };
        }"""
    )
    hexed = painted["raw"].lstrip("#")
    expected = [int(hexed[i:i + 2], 16) for i in (0, 2, 4)]

    # Within a point per channel: color-mix resolves through floats, so exact
    # equality would be testing IEEE rounding rather than the 0% identity.
    assert all(abs(a - b) <= 1 for a, b in zip(painted["shown"], expected)), (
        f"light mode altered a team colour: {painted['raw']} rendered as {painted['shown']}"
    )
