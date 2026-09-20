# Live Win Probability + Projected Scoring Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the live scoreboard from a score into a forecast. A game in progress should say what the model now thinks of it, and the leaderboard should say what that is worth to each player — without either number touching the graded, stored one.

**Architecture:** The win probability is a pure function in `elogim/elo.py`, computed from three inputs the app already has after PR #12: the current margin (`games.home_score`), the time left (`game_live.period` + `game_live.clock`), and the pregame line (`games.pregame_home_prob`). Final margin is modelled as a normal distribution whose mean decays toward the current score as the clock runs — the Pro-Football-Reference formulation. The one piece of real design is that the expected margin is derived from the *pregame probability* rather than from `elo_spread`, which is what makes the live number start exactly where the model line already is instead of jumping 2–4 points at kickoff. Projected scoring is then one line of arithmetic per pick over that probability, computed in a pass that runs alongside `get_leaderboard` and never inside it.

**Tech Stack:** Python 3.10+, Flask 3, SQLite (dev) / PostgreSQL via psycopg 3 (prod, Neon), pytest 8. `statistics.NormalDist` is stdlib and supplies both the CDF and its inverse. No new dependencies.

## Global Constraints

- **No new dependencies.** `pyproject.toml` stays as-is. `statistics.NormalDist` covers every distribution call here; do not reach for scipy or numpy.
- **Every SQL statement must work on both SQLite and PostgreSQL.** Use `?` placeholders (the `PGConnection` adapter rewrites them to `%s`). No SQLite-only syntax. Avoid a literal `%` in any SQL string — the adapter's `.replace("?", "%s")` makes that a psycopg formatting hazard.
- **Schema changes go in two places:** `_schema_statements()` for fresh databases and the migration block in `init_db()` for existing ones, plus an entry in `ADDED_COLUMNS` or `tests/test_schema_drift.py` will fail. A whole new *table* is the safe case — `CREATE TABLE IF NOT EXISTS` does reach a database that lacks it — but a new *column* on an existing table does not, which is how the deployed Neon database once went a schema behind.
- **Nothing here may change a stored score.** `get_scoreboard` and `get_leaderboard` keep their `completed = 1` filter exactly as it is. Projected points are computed in a parallel pass, returned under their own keys, and labelled as projections in the UI. A projection that leaks into `picks` or into season points is a bug, not a feature.
- **Preseason is `season_type = 1`** and must never influence `teams.elo`, the leaderboard, or model accuracy. A live preseason game may still show a win probability — that is display, not scoring.
- **The live strip only exists for a game in progress.** Everything added to it inherits `get_live_states`' staleness rule: a row older than `LIVE_STALE_AFTER` is not shown at all. A ten-minute-old win probability is worse than none, for the same reason a ten-minute-old down-and-distance is.
- Run tests with `pytest` from the repo root, then again with `TEST_DATABASE_URL=postgresql://... pytest` for anything touching SQL. The browser suite is `pytest tests/e2e` and needs `pip install .[e2e]`.

---

### Task 1: Freeze the pregame line at kickoff, not at final

`snapshot_pregame_line` currently runs only when a game goes **final**, so a game in progress has no frozen line at all. Without one, a live win probability would have to start from current team Elo — which moves as *other* games on the same slate finish. A 1pm game's number would drift at 4pm for reasons no viewer could see, which is precisely the drift the snapshot exists to prevent, just at a different moment.

The function is already idempotent (`if game["pregame_home_prob"] is not None: return`), so calling it earlier is safe and the existing final-time call becomes a no-op it already tolerates.

**Worth doing on its own merits.** Today a Sunday game's frozen line is computed from ratings that have already absorbed Thursday's result. Freezing at kickoff gives the line the model actually held when picks locked, which is what the column's name has always claimed.

**Scope of the change:** `pregame_home_prob` is read in exactly one place that matters — `data.py`, inside `get_week_games`, for the card's displayed "Model:" line. It does **not** feed `get_scoreboard`, `get_leaderboard` or `get_model_accuracy` (that last one reads the separate `model_predictions` table). So this is display-only, and nothing recomputes retroactively: the games already carrying a frozen line keep it.

**Files:**
- Modify: `elogim/espn.py` (`sync_scores`)
- Test: `tests/test_pregame_model_line.py`

**Interfaces:**
- Consumes: `elogim.data.snapshot_pregame_line` (unchanged)
- Produces: no new interface; `games.pregame_home_prob` is simply populated earlier in a game's life

- [ ] **Step 1: Write the failing test**

In `tests/test_pregame_model_line.py`, add a test that a game seen in progress gets its line frozen on that poll, and that a later rating change does not move it:

```python
def test_the_line_freezes_at_kickoff_not_at_the_final_whistle(db, monkeypatch):
    """A live game needs a line that does not move under it. Without this, a
    1pm game's win probability drifts at 4pm because other results moved the
    ratings -- the same drift snapshot_pregame_line already exists to stop."""
```

Set up a game with an `espn_id`, stub `fetch_week` to return it `STATUS_IN_PROGRESS` with a `live` dict, call `sync_scores`, and assert `pregame_home_prob IS NOT NULL`. Then move both teams' Elo, sync again with the game final, and assert the stored line is unchanged.

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Write minimal implementation**

In `sync_scores`, snapshot whenever the game is live *or* final, rather than only final. The existing final-only call stays where it is; the live case is the addition. Keep the comment explaining why — the reason is no longer only "before the ratings move" but also "so the live number has a fixed starting point".

- [ ] **Step 4: Run tests to verify they pass**, on both engines

- [ ] **Step 5: Commit**

---

### Task 2: `live_win_probability` in `elo.py`

A pure function, no database, in the module that already owns `win_probability` and `elo_spread`. Final margin as a normal distribution: mean = current margin + remaining expected margin, standard deviation = `13.45 * sqrt(fraction of regulation left)`.

**The non-obvious part, and the reason this task exists as its own step.** Do *not* take the expected margin from `elo_spread`. The normal model and the Elo logistic are different link functions and disagree by 2–4 points, so the card would visibly jump the moment a game started:

| Elo diff | Elo p | margin from `elo_spread` | normal p at kickoff | gap |
|---|---|---|---|---|
| 100 | 0.640 | 4.00 | 0.617 | +0.023 |
| 200 | 0.760 | 8.00 | 0.724 | +0.036 |
| 300 | 0.849 | 12.00 | 0.814 | +0.035 |

Instead derive the expected margin *from the pregame probability*: **μ₀ = σ · Φ⁻¹(p)**. The live number then reproduces the Elo line exactly at kickoff and moves continuously away from it. Measured on the prototype: 0.5000 → 0.5000, 0.6401 → 0.6400, 0.7597 → 0.7596, 0.8490 → 0.8489. The residual ~0.0002 is the ±0.5 continuity correction, not an error — **do not "fix" it**, and write the kickoff test with a tolerance rather than an equality.

**Files:**
- Modify: `elogim/elo.py`
- Test: `tests/test_live_win_probability.py` (new)

**Interfaces:**
- Consumes: `statistics.NormalDist`
- Produces:
  - `MARGIN_SD = 13.45`
  - `seconds_remaining(period: int | None, clock: float | None) -> int | None`
  - `live_win_probability(home_margin: int, seconds_left: int, pregame_home_prob: float) -> float`

- [ ] **Step 1: Write the failing test**

Create `tests/test_live_win_probability.py`. The anchors, all verified against the prototype:

- **At kickoff it is the Elo line.** For diffs 0/100/200/300, `live_win_probability(0, 3600, p)` is within 0.001 of `win_probability(...)`.
- **The real game.** BUF 27-17 with 3:28 left in the third (`seconds_remaining(3, 208.0) == 1108`) gives 90.9% / 92.0% / 93.0% for pregame lines of 50/55/60%. ESPN's own number for that moment was 91.8%. Pin as a range (85–97%), not a point — this asserts the model is sane, not that it matches a third party.
- **No time left.** `(+7, 0) -> 1.0`, `(-7, 0) -> 0.0`, `(0, 0) -> 0.5` — a tie at zero is overtime coming, not a loss. This is also the divide-by-zero guard.
- **Overtime runs on its own clock.** `seconds_remaining(5, 300) == 300`, not a negative number counted down from regulation. Tied in OT with 5:00 left is ≈ 0.5.
- **Halftime and end-of-quarter are just clock 0 in their period.** `seconds_remaining(2, 0) == 1800`, `seconds_remaining(3, 0) == 900`.
- **Symmetry.** With a pick'em pregame line, `live(+m) + live(-m) == 1.0`.
- **Monotone in time.** A 3-point lead is worth 0.624 with 30 minutes left and 0.884 with 2 minutes left.
- **Monotone in margin** at fixed time.
- **Missing inputs are None, not a crash.** `seconds_remaining(None, None) is None` — ESPN omits `period`/`clock` more often than you would like, and the caller has to be able to skip the chip.

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Write minimal implementation**

```python
MARGIN_SD = 13.45
REGULATION_SECONDS = 3600
_STANDARD_NORMAL = NormalDist()


def seconds_remaining(period, clock):
    """Seconds of play left, or None if ESPN did not say.

    `clock` is seconds left in the CURRENT period, which is what the
    scoreboard sends (208.0 at 3:28 of the third). Overtime is not
    "negative regulation": periods past the fourth run on their own
    clock, so they report it directly.
    """
    if period is None or clock is None:
        return None
    if period <= 4:
        return max(0, int((4 - period) * 900 + clock))
    return max(0, int(clock))


def live_win_probability(home_margin, seconds_left, pregame_home_prob):
    """Home win probability for a game in progress.

    Final margin is modelled as a normal whose mean is the current margin
    plus whatever is left of the pregame edge, and whose spread shrinks
    with the clock (Pro-Football-Reference's formulation; 13.45 is the
    historical standard deviation of NFL final margins).

    The expected margin is derived from `pregame_home_prob` rather than
    from elo_spread on purpose -- see the plan for the 2-4 point jump
    that the obvious version puts on the card at kickoff.
    """
    if seconds_left <= 0:
        # No clock left: the scoreboard is the answer. A tie is overtime
        # about to start, which is a coin flip, not a loss.
        if home_margin > 0:
            return 1.0
        return 0.0 if home_margin < 0 else 0.5

    frac = min(1.0, seconds_left / REGULATION_SECONDS)
    mu = home_margin + MARGIN_SD * _STANDARD_NORMAL.inv_cdf(pregame_home_prob) * frac
    dist = NormalDist(mu, MARGIN_SD * (frac ** 0.5))
    # Continuity correction: NFL margins are whole numbers, so the half-point
    # band around zero is the tie, and a tie is half a win.
    below = dist.cdf(0.5)
    return (1 - below) + 0.5 * (below - dist.cdf(-0.5))
```

- [ ] **Step 4: Run tests to verify they pass**

- [ ] **Step 5: Commit**

---

### Task 3: Put the number on the card

**Files:**
- Modify: `elogim/data.py` (`get_week_games`), `elogim/templates/index.html`, `elogim/static/style.css`
- Test: `tests/test_live_scoreboard.py`

**Interfaces:**
- Consumes: `elogim.elo.live_win_probability`, `seconds_remaining`; `game["live"]`, `game["pregame_home_prob"]`
- Produces: `game["live"]["home_win_prob"]` / `["away_win_prob"]` (percentages, one decimal, matching how `home_prob` is already rounded), present only when both a live row and a frozen line exist

- [ ] **Step 1: Write the failing test**

A live game with a frozen line carries `live.home_win_prob`; a live game *without* one carries no probability rather than a guess (this is the Task 1 dependency made explicit); a stale live row carries none, inheriting `LIVE_STALE_AFTER`; a completed game carries none.

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Write minimal implementation**

In `get_week_games`, after `g["live"]` is attached: if there is a live row, a frozen line, and both scores, compute and attach. Skip silently otherwise — the chip is optional in exactly the way every other live chip is.

- [ ] **Step 4: Render it**

In the live strip, alongside possession and down-and-distance: `BUF 92%`. **Leave the pregame model line where it is** at the foot of the card. Showing both is the point — the forecast, and where it has gone. Do not replace the model line with the live one.

- [ ] **Step 5: Verify in the browser** — `pytest tests/e2e`, plus a screenshot in both schemes. The live strip is already dense on a phone; check it still wraps rather than overflowing.

- [ ] **Step 6: Commit**

---

### Task 4: Projected points on the leaderboard

The payoff. For each unfinished game a player has picked, the expected Brier points are `wp * brier_points(pick, 1) + (1 - wp) * brier_points(pick, 0)` — "+4.2 if Buffalo holds, −11.8 if they don't".

**Files:**
- Modify: `elogim/data.py`, `elogim/app.py` (`_render_week`), `elogim/templates/index.html`
- Test: `tests/test_projected_scoring.py` (new)

**Interfaces:**
- Produces: `get_projected_points(db, season, week) -> dict[str, dict]` keyed by username, carrying `projected`, `swing_up`, `swing_down`

- [ ] **Step 1: Write the failing test**

The invariants that matter more than the arithmetic:

- **A projection never reaches stored points.** `get_scoreboard` and `get_leaderboard` return exactly what they returned before, for the same data, with games in progress on the board. Assert this directly — it is the whole risk of this task.
- A player with no picks on the live games has no projection (None, not 0.0 — the existing `week_points` convention).
- With `wp = 1.0` the projection equals the points the pick would actually score.
- A 50/50 pick projects 0.0 regardless of `wp`, because that is what Brier does.
- Preseason games project on the preseason board only.

- [ ] **Step 2: Run test to verify it fails**

- [ ] **Step 3: Write minimal implementation**

One query for the week's picks on unfinished games with live probabilities, then the arithmetic in Python — the same shape as `get_leaderboard`'s `build()`, and deliberately not a second pass inside it.

- [ ] **Step 4: Render it** — a muted "+4.2 projected" beside each row, visually subordinate to the real number and explicitly labelled. Never sum it into the season total.

- [ ] **Step 5: Run tests on both engines, plus the browser suite**

- [ ] **Step 6: Commit**

---

### Task 5: `/api/live` partial refresh

Independent of Tasks 1–4 and can jump the queue. The page currently full-reloads every 60s (`index.html`, the `INTERVAL` block), which discards scroll position and re-runs all of `_render_week` — leaderboard, ratings, model accuracy — for every client on every tick.

**Not SSE or WebSockets.** An idle open connection keeps the Render instance awake and eats the ~177 hours/month of headroom DEPLOY.md budgets. Polling is the correct answer on this hosting.

**Files:**
- Modify: `elogim/app.py`, `elogim/templates/index.html`
- Test: `tests/test_live_api.py` (new), `tests/e2e/`

**Interfaces:**
- Produces: `GET /api/live?week=N` → `{"games": {game_id: {score, detail, down_distance, possession, is_red_zone, home_win_prob}}, "projected": {...}}`

- [ ] **Step 1: Write the failing test** — the route requires a session like every other route; it returns only games with something live about them; it 400s on a bad week rather than 500ing.
- [ ] **Step 2: Run test to verify it fails**
- [ ] **Step 3: Write minimal implementation** — read-only, no sync, no ESPN call. This runs once a minute per open tab; it must not become a sync trigger.
- [ ] **Step 4: Patch the DOM from it**, keeping the existing full reload as the no-JS fallback and as the path when the shape of the page changes (a game going final adds a winner highlight the patcher should not try to reproduce).
- [ ] **Step 5: Browser test** that a score changes without the page navigating, and that an in-flight pick save is not disturbed — reuse the `busy()` guard the reload already respects.
- [ ] **Step 6: Commit**

---

### Task 6 (optional): Probability history

Only worth doing if the swing chart is wanted. One row per poll per live game — roughly 4k rows/week, trivial against Neon's 0.5 GB free tier.

**Files:** `elogim/data.py` (new `win_prob_history` table), `elogim/templates/index.html`

Follow `game_live`'s precedent: a new table rather than columns on `games`, and think about retention before writing the first row — unlike `game_live`, these rows are *meant* to outlive the game, so decide explicitly how many seasons are kept.

---

## Build Order

| Task | What | Depends On |
|---|---|---|
| 1 | Freeze the pregame line at kickoff | PR #12 (`game_live`) |
| 2 | `live_win_probability` in `elo.py` | — (pure function, can be written first) |
| 3 | Show it on the card | 1, 2 |
| 4 | Projected points | 3 |
| 5 | `/api/live` partial refresh | — (independent; 3 and 4 enrich it if already done) |
| 6 | Probability history + chart | 3 |

Tasks 1–3 are one PR: the win probability end to end. Task 4 is a small follow-up. Task 5 is independent and can be taken whenever the full-page reload becomes annoying enough.

**Explicitly out of scope, and not by accident:** adjusting the win probability for possession, down, distance or timeouts. A team with the ball up 3 with two minutes left is genuinely far better off than one without it, and the model here cannot tell the difference. Fitting that needs nflverse play-by-play; without it you are inventing coefficients. The plain model already lands within a point of ESPN's on the case measured above, which is the bar this needs to clear.
