# Preseason Support + Simplified Login Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the 2026 NFL preseason pickable by the family without letting it touch team Elo or regular-season scoring, and replace name+PIN+invite-code sign-in with one shared link plus a 4-digit code.

**Architecture:** Preseason weeks become negative internal weeks (−4…−1) via a new pure-function module `elogim/weeks.py` that owns every ESPN↔internal week conversion, replacing the arithmetic currently duplicated across four call sites. Isolation is enforced by filtering on the existing `games.season_type` column at each of the three Elo writers and the three season-scoped scoring queries. Login keeps the existing hashed-PIN storage but drops free-text names and self-signup: players are picked from an admin-managed roster, then enter a 4-digit code guarded by a failed-attempt lockout.

**Tech Stack:** Python 3.10+, Flask 3, SQLite (dev) / PostgreSQL via psycopg 3 (prod, Neon), pytest 8, werkzeug password hashing. No new dependencies.

## Global Constraints

- **No new dependencies.** `pyproject.toml` stays as-is.
- **Every SQL statement must work on both SQLite and PostgreSQL.** Use `?` placeholders (the `PGConnection` adapter at `data.py:32` rewrites them to `%s`). Never use SQLite-only syntax such as `INSERT OR REPLACE`.
- **Schema changes go in two places:** `_schema_statements()` for fresh databases and the migration block in `init_db()` for existing ones (Postgres: `ADD COLUMN IF NOT EXISTS`; SQLite: the `PRAGMA table_info` guard in `_migrate_sqlite`). Production Neon already has data — migrations must be additive.
- **Internal week numbering:** −4 = Hall of Fame, −3…−1 = Preseason 1–3, 0 = never used, 1–18 = regular, 19 = Wild Card, 20 = Divisional, 21 = Conference, 22 = Pro Bowl, 23 = Super Bowl.
- **Preseason is `season_type = 1`** and must never influence `teams.elo`, the player leaderboard, the player scoreboard, or model accuracy.
- **Codes are exactly 4 digits** (`^\d{4}$`), stored only as a werkzeug hash. Never store or display a code in plaintext.
- Run tests with `pytest` from the repo root. Optionally re-run against Postgres with `TEST_DATABASE_URL=postgresql://... pytest`.

---

### Task 1: Week mapping module

Extracts every ESPN↔internal week conversion into one tested module. Four call sites currently duplicate this arithmetic and three of them silently drop preseason.

**Files:**
- Create: `elogim/weeks.py`
- Test: `tests/test_weeks.py`

**Interfaces:**
- Consumes: nothing
- Produces:
  - `espn_to_internal(espn_week: int, season_type: int) -> int`
  - `internal_to_espn(week: int) -> tuple[int, int]` returning `(espn_week, season_type)`
  - `season_type_for(week: int) -> int`
  - `is_preseason(week: int) -> bool`
  - `week_label(week: int) -> str` — short, for the week nav
  - `week_title(week: int) -> str` — long, for the section heading
  - `PHASE_PRESEASON = "preseason"`, `PHASE_REGULAR = "regular"`
  - `phase_for(week: int) -> str`

- [ ] **Step 1: Write the failing test**

Create `tests/test_weeks.py`:

```python
"""Tests for ESPN <-> internal week mapping."""

import pytest

from elogim.weeks import (
    PHASE_PRESEASON,
    PHASE_REGULAR,
    espn_to_internal,
    internal_to_espn,
    is_preseason,
    phase_for,
    season_type_for,
    week_label,
    week_title,
)


@pytest.mark.parametrize(
    "espn_week,season_type,internal",
    [
        (1, 1, -4),   # Hall of Fame game
        (2, 1, -3),   # Preseason 1
        (3, 1, -2),   # Preseason 2
        (4, 1, -1),   # Preseason 3
        (1, 2, 1),    # Week 1
        (18, 2, 18),  # Week 18
        (1, 3, 19),   # Wild Card
        (4, 3, 22),   # Pro Bowl
        (5, 3, 23),   # Super Bowl
    ],
)
def test_espn_to_internal(espn_week, season_type, internal):
    assert espn_to_internal(espn_week, season_type) == internal


@pytest.mark.parametrize(
    "espn_week,season_type",
    [(1, 1), (2, 1), (3, 1), (4, 1), (1, 2), (18, 2), (1, 3), (4, 3), (5, 3)],
)
def test_round_trip(espn_week, season_type):
    internal = espn_to_internal(espn_week, season_type)
    assert internal_to_espn(internal) == (espn_week, season_type)


def test_season_type_for():
    assert season_type_for(-4) == 1
    assert season_type_for(-1) == 1
    assert season_type_for(1) == 2
    assert season_type_for(18) == 2
    assert season_type_for(19) == 3
    assert season_type_for(23) == 3


def test_is_preseason():
    assert is_preseason(-1)
    assert not is_preseason(1)
    assert not is_preseason(23)


def test_phase_for():
    assert phase_for(-1) == PHASE_PRESEASON
    assert phase_for(1) == PHASE_REGULAR
    assert phase_for(23) == PHASE_REGULAR


def test_week_label():
    assert week_label(-4) == "HOF"
    assert week_label(-3) == "PRE 1"
    assert week_label(-1) == "PRE 3"
    assert week_label(5) == "5"
    assert week_label(19) == "WC"
    assert week_label(22) == "PB"
    assert week_label(23) == "SB"


def test_week_title():
    assert week_title(-4) == "Hall of Fame Game"
    assert week_title(-3) == "Preseason Week 1"
    assert week_title(5) == "Week 5 Matchups"
    assert week_title(19) == "Wild Card Round"
    assert week_title(22) == "Pro Bowl"
    assert week_title(23) == "Super Bowl"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_weeks.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'elogim.weeks'`

- [ ] **Step 3: Write minimal implementation**

Create `elogim/weeks.py`:

```python
"""Conversion between ESPN's week numbering and our internal numbering.

ESPN splits the calendar into season types: 1 = preseason (weeks 1-4, where
week 1 is the Hall of Fame game), 2 = regular season (weeks 1-18), and
3 = postseason (weeks 1-5, where week 4 is the Pro Bowl and 5 is the
Super Bowl).

We flatten those into a single ordered integer so games sort chronologically
with a plain ORDER BY week:

    -4        Hall of Fame game
    -3 .. -1  Preseason weeks 1-3
     0        never used
     1 .. 18  Regular season
    19 .. 23  Wild Card, Divisional, Conference, Pro Bowl, Super Bowl
"""

PRESEASON_OFFSET = 5
POSTSEASON_OFFSET = 18

PHASE_PRESEASON = "preseason"
PHASE_REGULAR = "regular"

_LABELS = {-4: "HOF", 19: "WC", 20: "DIV", 21: "CONF", 22: "PB", 23: "SB"}

_TITLES = {
    -4: "Hall of Fame Game",
    19: "Wild Card Round",
    20: "Divisional Round",
    21: "Conference Championships",
    22: "Pro Bowl",
    23: "Super Bowl",
}


def espn_to_internal(espn_week: int, season_type: int) -> int:
    """Map an ESPN (week, season_type) pair to our internal week number."""
    if season_type == 1:
        return espn_week - PRESEASON_OFFSET
    if season_type == 3:
        return espn_week + POSTSEASON_OFFSET
    return espn_week


def internal_to_espn(week: int) -> tuple[int, int]:
    """Inverse of espn_to_internal. Returns (espn_week, season_type)."""
    if week < 0:
        return (week + PRESEASON_OFFSET, 1)
    if week > POSTSEASON_OFFSET:
        return (week - POSTSEASON_OFFSET, 3)
    return (week, 2)


def season_type_for(week: int) -> int:
    """The ESPN season type an internal week belongs to."""
    return internal_to_espn(week)[1]


def is_preseason(week: int) -> bool:
    return week < 0


def phase_for(week: int) -> str:
    """Which scoring phase an internal week belongs to."""
    return PHASE_PRESEASON if is_preseason(week) else PHASE_REGULAR


def week_label(week: int) -> str:
    """Short label for the week navigation."""
    if week in _LABELS:
        return _LABELS[week]
    if week < 0:
        return f"PRE {week + 4}"
    return str(week)


def week_title(week: int) -> str:
    """Long label for the games section heading."""
    if week in _TITLES:
        return _TITLES[week]
    if week < 0:
        return f"Preseason Week {week + 4}"
    return f"Week {week} Matchups"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `pytest tests/test_weeks.py -v`
Expected: PASS (all cases)

- [ ] **Step 5: Commit**

```bash
git add elogim/weeks.py tests/test_weeks.py
git commit -m "Add week mapping module covering preseason and postseason"
```

---

### Task 2: Keep preseason results out of Elo

Three functions mutate `teams.elo` from game results. All three must skip `season_type = 1`.

**Files:**
- Modify: `elogim/data.py` (`enter_score`, around line 456)
- Modify: `elogim/app.py` (`_update_elo_for_completed`, around line 348)
- Modify: `elogim/tasks.py` (`_update_elo_for_week`, around line 59)
- Test: `tests/test_preseason.py`

**Interfaces:**
- Consumes: `elogim.weeks` (Task 1) — not required by this task's code, but the same numbering
- Produces: no new signatures; behavioural guarantee that `teams.elo` is unchanged by `season_type = 1` games

- [ ] **Step 1: Write the failing test**

Create `tests/test_preseason.py`:

```python
"""Preseason must be pickable but must not affect Elo or season scoring."""

import os

import pytest

import elogim.data as data
from elogim.data import enter_score, get_db, init_db

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]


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


def _add_game(db, season=2026, week=1, home="KC", away="BAL", season_type=2):
    row = db.execute(
        """INSERT INTO games (season, week, home_team, away_team, season_type)
           VALUES (?, ?, ?, ?, ?) RETURNING id""",
        (season, week, home, away, season_type),
    ).fetchone()
    db.commit()
    return row["id"]


def _elo(db, abbr):
    return db.execute("SELECT elo FROM teams WHERE abbr = ?", (abbr,)).fetchone()["elo"]


def test_enter_score_ignores_elo_for_preseason(db):
    before_kc, before_bal = _elo(db, "KC"), _elo(db, "BAL")
    gid = _add_game(db, week=-2, season_type=1)
    enter_score(db, gid, 31, 3)
    assert _elo(db, "KC") == before_kc
    assert _elo(db, "BAL") == before_bal


def test_enter_score_still_updates_elo_for_regular_season(db):
    before_kc = _elo(db, "KC")
    gid = _add_game(db, week=1, season_type=2)
    enter_score(db, gid, 31, 3)
    assert _elo(db, "KC") > before_kc


def test_preseason_game_is_marked_completed(db):
    gid = _add_game(db, week=-2, season_type=1)
    enter_score(db, gid, 31, 3)
    row = db.execute("SELECT completed, home_score FROM games WHERE id = ?", (gid,)).fetchone()
    assert row["completed"] == 1
    assert row["home_score"] == 31
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_preseason.py -v`
Expected: `test_enter_score_ignores_elo_for_preseason` FAILS — Elo changes because `enter_score` applies ratings unconditionally. The other two pass.

- [ ] **Step 3: Write minimal implementation**

In `elogim/data.py`, replace the body of `enter_score` after the game lookup (currently lines 461-473) with:

```python
    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1, elo_applied = 1 WHERE id = ?",
        (home_score, away_score, game_id),
    )

    # Preseason results are noise (starters barely play) and must never move
    # team ratings. Record the score, skip the Elo update.
    season_type = game["season_type"] if "season_type" in game.keys() else 2
    if season_type == 1:
        db.commit()
        return

    home_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (game["home_team"],)).fetchone()["elo"]
    away_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (game["away_team"],)).fetchone()["elo"]
    is_neutral = bool(game["neutral"]) if "neutral" in game.keys() else False
    new_home, new_away = update_ratings(home_elo, away_elo, home_score, away_score, is_neutral)

    db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_home, game["home_team"]))
    db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_away, game["away_team"]))
    db.commit()
```

In `elogim/app.py`, in `_update_elo_for_completed`, change the query (currently lines 351-354) to:

```python
    games = db.execute(
        """SELECT g.* FROM games g
           WHERE g.season = ? AND g.week = ? AND g.completed = 1
           AND g.home_score IS NOT NULL AND g.elo_applied = 0
           AND g.season_type != 1""",
        (season, week),
    ).fetchall()
```

In `elogim/tasks.py`, in `_update_elo_for_week`, change the query (currently lines 61-66) to:

```python
    games = db.execute(
        """SELECT * FROM games
           WHERE season = ? AND week = ? AND completed = 1
           AND home_score IS NOT NULL AND elo_applied = 0
           AND season_type != 1""",
        (season, week),
    ).fetchall()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_preseason.py tests/test_multiuser.py -v`
Expected: PASS — including the existing multiuser Elo tests, which must not regress.

- [ ] **Step 5: Commit**

```bash
git add elogim/data.py elogim/app.py elogim/tasks.py tests/test_preseason.py
git commit -m "Keep preseason results out of team Elo ratings"
```

---

### Task 3: Split preseason and regular-season scoring

Three queries scope by `season` alone and would absorb preseason games. All three gain a `phase` argument.

**Files:**
- Modify: `elogim/data.py` (`get_scoreboard` ~line 485, `get_leaderboard` ~line 519)
- Modify: `elogim/models.py` (`get_model_accuracy` ~line 181)
- Test: `tests/test_preseason.py` (append)

**Interfaces:**
- Consumes: `PHASE_PRESEASON`, `PHASE_REGULAR` from `elogim.weeks` (Task 1)
- Produces:
  - `get_scoreboard(db, season, user_id=None, phase=PHASE_REGULAR) -> dict`
  - `get_leaderboard(db, season, phase=PHASE_REGULAR) -> list[dict]`
  - `get_model_accuracy(db, season, phase=PHASE_REGULAR) -> dict[str, dict]`

All three default to `PHASE_REGULAR` so existing callers keep their current behaviour.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_preseason.py`:

```python
from elogim.data import get_leaderboard, get_or_create_user, get_scoreboard, make_pick
from elogim.models import get_model_accuracy
from elogim.weeks import PHASE_PRESEASON, PHASE_REGULAR


def _completed_game(db, week, season_type, home_score, away_score, season=2026):
    gid = _add_game(db, season=season, week=week, season_type=season_type)
    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1 WHERE id = ?",
        (home_score, away_score, gid),
    )
    db.commit()
    return gid


def test_scoreboard_and_leaderboard_ignore_preseason(db):
    alice = get_or_create_user(db, "alice")

    # One preseason game and one regular game, both picked confidently and
    # both won by the home team.
    pre = _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
    reg = _completed_game(db, week=1, season_type=2, home_score=24, away_score=17)
    for gid in (pre, reg):
        db.execute(
            "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
            (alice["id"], gid, "KC", 0.9),
        )
    db.commit()

    regular = get_scoreboard(db, 2026, alice["id"], phase=PHASE_REGULAR)
    preseason = get_scoreboard(db, 2026, alice["id"], phase=PHASE_PRESEASON)

    assert regular["total_games"] == 1
    assert preseason["total_games"] == 1

    reg_board = get_leaderboard(db, 2026, phase=PHASE_REGULAR)
    pre_board = get_leaderboard(db, 2026, phase=PHASE_PRESEASON)
    assert reg_board[0]["picks"] == 1
    assert pre_board[0]["picks"] == 1
    # Same pick on both, so identical points — but counted separately, not summed.
    assert reg_board[0]["points"] == pre_board[0]["points"]


def test_scoreboard_defaults_to_regular_season(db):
    alice = get_or_create_user(db, "alice")
    _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
    board = get_scoreboard(db, 2026, alice["id"])
    assert board["total_games"] == 0


def test_model_accuracy_ignores_preseason(db):
    from elogim.models import init_models

    init_models(db)
    pre = _completed_game(db, week=-2, season_type=1, home_score=31, away_score=3)
    reg = _completed_game(db, week=1, season_type=2, home_score=24, away_score=17)
    for gid in (pre, reg):
        db.execute(
            """INSERT INTO model_predictions (model_name, game_id, home_prob, spread)
               VALUES (?, ?, ?, ?)""",
            ("538 Elo", gid, 0.6, -3.0),
        )
    db.commit()

    regular = get_model_accuracy(db, 2026, phase=PHASE_REGULAR)
    preseason = get_model_accuracy(db, 2026, phase=PHASE_PRESEASON)
    # The registered model's display name is "538 Elo" (models.py:71).
    assert regular["538 Elo"]["total"] == 1
    assert preseason["538 Elo"]["total"] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_preseason.py -v`
Expected: FAIL with `TypeError: get_scoreboard() got an unexpected keyword argument 'phase'`

- [ ] **Step 3: Write minimal implementation**

In `elogim/data.py`, add near the top with the other imports:

```python
from elogim.weeks import PHASE_PRESEASON, PHASE_REGULAR
```

Add this helper just above `get_scoreboard`:

```python
def phase_clause(phase: str, alias: str = "g") -> str:
    """SQL fragment restricting games to one scoring phase.

    Preseason (season_type 1) scores on its own board; the regular board
    covers the regular season and playoffs together.
    """
    if phase == PHASE_PRESEASON:
        return f"AND {alias}.season_type = 1"
    return f"AND {alias}.season_type >= 2"
```

Change `get_scoreboard`'s signature and query:

```python
def get_scoreboard(db, season: int, user_id: int | None = None, phase: str = PHASE_REGULAR) -> dict:
    """Get a user's scoring for one phase of a season using 538 Brier points."""
    games = db.execute(
        "SELECT g.*, p.picked_team, p.home_prob AS user_home_prob "
        "FROM games g LEFT JOIN picks p ON g.id = p.game_id AND p.user_id = ? "
        f"WHERE g.season = ? AND g.completed = 1 {phase_clause(phase)}",
        (user_id, season),
    ).fetchall()
```

The rest of `get_scoreboard`'s body is unchanged.

Change `get_leaderboard`'s signature and query:

```python
def get_leaderboard(db, season: int, phase: str = PHASE_REGULAR) -> list[dict]:
    """Rank all users by 538 Brier points for one phase of a season, tagged
    with each player's rank movement since the most recently completed week."""
    rows = db.execute(
        f"""SELECT u.id, u.username, p.home_prob, g.home_score, g.away_score, g.week
           FROM users u
           LEFT JOIN picks p ON p.user_id = u.id
           LEFT JOIN games g ON g.id = p.game_id
               AND g.season = ? AND g.completed = 1 AND g.home_score IS NOT NULL
               {phase_clause(phase)}""",
        (season,),
    ).fetchall()
```

The rest of `get_leaderboard`'s body is unchanged.

In `elogim/models.py`, change `get_model_accuracy`:

```python
def get_model_accuracy(db, season: int, phase: str = None) -> dict[str, dict]:
    """Get accuracy stats and 538-style Brier points for each model, scoped
    to one phase of the season (preseason scores separately)."""
    from elogim.data import brier_points, phase_clause
    from elogim.weeks import PHASE_REGULAR

    if phase is None:
        phase = PHASE_REGULAR

    results = {}
    for model in _registry:
        preds = db.execute(
            f"""SELECT mp.home_prob, g.home_team, g.away_team,
                      g.home_score, g.away_score
               FROM model_predictions mp
               JOIN games g ON mp.game_id = g.id
               WHERE mp.model_name = ? AND g.season = ? AND g.completed = 1
               AND g.home_score IS NOT NULL
               {phase_clause(phase)}""",
            (model.name, season),
        ).fetchall()
```

The rest of `get_model_accuracy`'s body is unchanged.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/ -v`
Expected: PASS — the whole suite, since all three functions default to the previous behaviour.

- [ ] **Step 5: Commit**

```bash
git add elogim/data.py elogim/models.py tests/test_preseason.py
git commit -m "Score preseason on its own board, separate from the season"
```

---

### Task 4: Sync preseason from ESPN

Replaces the duplicated week arithmetic at four call sites with `elogim.weeks`, which makes preseason sync instead of being discarded.

**Files:**
- Modify: `elogim/espn.py` (`sync_week` ~line 111, `sync_scores` ~line 174)
- Modify: `elogim/app.py` (`_sync_if_stale` ~line 202, `do_sync` ~line 279)
- Modify: `elogim/tasks.py` (`poll_scores` ~line 37)
- Test: `tests/test_preseason.py` (append)

**Interfaces:**
- Consumes: `espn_to_internal`, `internal_to_espn` from `elogim.weeks` (Task 1)
- Produces: no new signatures

- [ ] **Step 1: Write the failing test**

Append to `tests/test_preseason.py`:

```python
def test_sync_week_stores_preseason_games(db, monkeypatch):
    """A preseason internal week must fetch ESPN seasontype=1 and store the
    games with season_type = 1."""
    import elogim.espn as espn

    captured = {}

    def fake_fetch(season, week, season_type=2, timeout=15):
        captured["season"] = season
        captured["week"] = week
        captured["season_type"] = season_type
        return [
            {
                "espn_id": "401700001",
                "home_team": "KC",
                "away_team": "BAL",
                "home_score": None,
                "away_score": None,
                "kickoff": "2026-08-21T00:00Z",
                "status": "STATUS_SCHEDULED",
                "neutral": False,
                "season_type": season_type,
            }
        ]

    monkeypatch.setattr(espn, "fetch_week", fake_fetch)
    result = espn.sync_week(db, 2026, -2, season_type=1)

    assert captured["week"] == 3       # internal -2 -> ESPN preseason week 3
    assert captured["season_type"] == 1
    assert result["inserted"] == 1

    row = db.execute("SELECT week, season_type FROM games WHERE espn_id = ?", ("401700001",)).fetchone()
    assert row["week"] == -2
    assert row["season_type"] == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_preseason.py::test_sync_week_stores_preseason_games -v`
Expected: FAIL — `captured["week"]` is `-2`, not `3`, because `sync_week`'s conversion only handles postseason.

- [ ] **Step 3: Write minimal implementation**

In `elogim/espn.py`, add at the top with the other imports:

```python
from elogim.weeks import internal_to_espn
```

In `sync_week`, replace the conversion line (currently line 111):

```python
    espn_week, _ = internal_to_espn(week)
```

In `sync_scores`, replace the conversion line (currently line 174) with the same:

```python
    espn_week, _ = internal_to_espn(week)
```

In `elogim/app.py`, replace the mapping block in `_sync_if_stale` (currently lines 205-212) with:

```python
        from elogim.espn import get_current_nfl_week, sync_scores
        from elogim.weeks import espn_to_internal

        espn_season, espn_week, espn_st = get_current_nfl_week()
        if espn_st not in (1, 2, 3):
            return  # offseason
        internal_week = espn_to_internal(espn_week, espn_st)
        sync_scores(db, espn_season, internal_week, espn_st)
        _update_elo_for_completed(db, espn_season, internal_week)
```

In `elogim/app.py`, replace the mapping block in `do_sync` (currently lines 280-292) with:

```python
    from elogim.weeks import espn_to_internal

    try:
        espn_season, espn_week, espn_st = get_current_nfl_week()
        if espn_st not in (1, 2, 3):
            # True offseason — nothing live to sync.
            return jsonify({"ok": True, "inserted": 0, "updated": 0, "completed": 0})
        internal_week = espn_to_internal(espn_week, espn_st)

        result = sync_week(g.db, espn_season, internal_week, espn_st)
```

The rest of `do_sync`'s body (storing predictions, updating Elo, snapshotting, writing settings) is unchanged.

In `elogim/app.py`, `do_sync_week` currently derives the season type from the week number; replace lines 315-316 with:

```python
    espn_week, season_type = internal_to_espn(week)
```

and add `from elogim.weeks import internal_to_espn` alongside the existing `from elogim.espn import sync_week` import in that function.

In `elogim/tasks.py`, replace the mapping block in `poll_scores` (currently lines 37-42) with:

```python
        from elogim.weeks import espn_to_internal

        if espn_st not in (1, 2, 3):
            return  # offseason, nothing to poll
        internal_week = espn_to_internal(espn_week, espn_st)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/ -v`
Expected: PASS

- [ ] **Step 5: Verify against the live ESPN API**

Run:

```bash
python -c "
from elogim.espn import get_current_nfl_week
from elogim.weeks import espn_to_internal, week_title
s, w, st = get_current_nfl_week()
print(f'ESPN: season={s} week={w} season_type={st}')
print('internal week:', espn_to_internal(w, st), '->', week_title(espn_to_internal(w, st)))
"
```

Expected (as of 2026-08-17): `ESPN: season=2026 week=2 season_type=1` and `internal week: -3 -> Preseason Week 1`.

- [ ] **Step 6: Commit**

```bash
git add elogim/espn.py elogim/app.py elogim/tasks.py tests/test_preseason.py
git commit -m "Sync preseason games from ESPN into negative internal weeks"
```

---

### Task 5: Fix advance_week's season rollover

`advance_week` treats "no games in week + 1" as "the season is over" and regresses every team's Elo. That is wrong at the preseason/regular boundary (week 0 is never populated), at the Pro Bowl (week 22 always syncs zero games because `espn.py` filters out the AFC/NFC pseudo-teams), and any time the next week has not been synced yet.

**Files:**
- Modify: `elogim/data.py` (`advance_week` ~line 569)
- Test: `tests/test_preseason.py` (append)

**Interfaces:**
- Consumes: `season_type_for` from `elogim.weeks` (Task 1)
- Produces: `advance_week(db) -> None` — same signature, raises `ValueError` where it previously rolled the season over

- [ ] **Step 1: Write the failing test**

Append to `tests/test_preseason.py`:

```python
from elogim.data import advance_week, set_setting


def _set_current(db, season, week):
    set_setting(db, "current_season", str(season))
    set_setting(db, "current_week", str(week))
    db.commit()


def test_advance_from_preseason_reaches_week_one(db):
    _completed_game(db, week=-1, season_type=1, home_score=10, away_score=7)
    _add_game(db, week=1, season_type=2)  # Week 1 synced, still scheduled
    _set_current(db, 2026, -1)

    advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    week = db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"]
    assert season == "2026"   # must NOT roll to 2027
    assert week == "1"        # skips the empty week 0


def test_advance_refuses_when_next_week_not_synced(db):
    before_kc = _elo(db, "KC")
    _completed_game(db, week=-1, season_type=1, home_score=10, away_score=7)
    _set_current(db, 2026, -1)

    with pytest.raises(ValueError, match="[Ss]ync"):
        advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    assert season == "2026"
    assert _elo(db, "KC") == before_kc   # no mean reversion applied


def test_advance_skips_empty_pro_bowl_week(db):
    _completed_game(db, week=21, season_type=3, home_score=20, away_score=17)
    _add_game(db, week=23, season_type=3)  # Super Bowl; week 22 Pro Bowl is empty
    _set_current(db, 2026, 21)

    advance_week(db)

    week = db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"]
    assert week == "23"


def test_advance_rolls_over_after_super_bowl(db):
    before_kc = _elo(db, "KC")
    _completed_game(db, week=23, season_type=3, home_score=20, away_score=17)
    _set_current(db, 2026, 23)

    advance_week(db)

    season = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"]
    week = db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"]
    assert season == "2027"
    assert week == "1"
    assert _elo(db, "KC") != before_kc   # mean reversion applied
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_preseason.py -k advance -v`
Expected: `test_advance_from_preseason_reaches_week_one`, `test_advance_refuses_when_next_week_not_synced`, and `test_advance_skips_empty_pro_bowl_week` all FAIL — each rolls the season to 2027 instead.

- [ ] **Step 3: Write minimal implementation**

In `elogim/data.py`, add to the `elogim.weeks` import line from Task 3:

```python
from elogim.weeks import PHASE_PRESEASON, PHASE_REGULAR, season_type_for
```

Replace `advance_week` entirely:

```python
def advance_week(db) -> None:
    season, week = get_current_season_week(db)
    incomplete = db.execute(
        "SELECT COUNT(*) AS c FROM games WHERE season = ? AND week = ? AND completed = 0",
        (season, week),
    ).fetchone()["c"]
    if incomplete > 0:
        raise ValueError(f"Cannot advance: {incomplete} games still incomplete in week {week}")

    # Find the next week in this season that actually has games. Skipping to
    # the next *populated* week matters because week 0 is never used and the
    # Pro Bowl week is always empty (its AFC/NFC teams are filtered out).
    next_row = db.execute(
        "SELECT MIN(week) AS w FROM games WHERE season = ? AND week > ?",
        (season, week),
    ).fetchone()
    next_week = next_row["w"] if next_row else None

    if next_week is not None:
        db.execute("UPDATE settings SET value = ? WHERE key = 'current_week'", (str(next_week),))
        db.commit()
        return

    # Nothing later in this season. Only the postseason ending means the
    # season is genuinely over — anywhere else it just means ESPN has not
    # been synced that far yet, and rolling over would wrongly regress
    # every team's Elo toward the mean.
    if season_type_for(week) != 3:
        raise ValueError(
            f"No games after week {week} in season {season}. "
            "Sync from ESPN before advancing."
        )

    db.execute("UPDATE settings SET value = ? WHERE key = 'current_season'", (str(season + 1),))
    db.execute("UPDATE settings SET value = '1' WHERE key = 'current_week'")
    for team in db.execute("SELECT abbr, elo FROM teams").fetchall():
        new_elo = regress_to_mean(team["elo"])
        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_elo, team["abbr"]))

    db.commit()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/ -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add elogim/data.py tests/test_preseason.py
git commit -m "Only roll the season over after the postseason ends"
```

---

### Task 6: Show preseason in the UI

**Files:**
- Modify: `elogim/app.py` (`_render_week` ~line 148)
- Modify: `elogim/templates/index.html` (week nav ~line 77, section title ~line 103, leaderboard heading ~line 293, add-game form ~line 369)

**Interfaces:**
- Consumes: `week_label`, `week_title`, `phase_for`, `PHASE_PRESEASON` from `elogim.weeks` (Task 1); the `phase` arguments from Task 3
- Produces: `_render_week` passes `phase`, `week_label`, and `week_title` into the template

- [ ] **Step 1: Update `_render_week` to pass phase through**

In `elogim/app.py`, replace `_render_week` (lines 148-175) with:

```python
def _render_week(season: int, week: int | None = None):
    from elogim.models import get_model_accuracy, get_models
    from elogim.weeks import PHASE_PRESEASON, phase_for, week_label, week_title

    _, current_week = get_current_season_week(g.db)
    all_weeks = g.db.execute(
        "SELECT DISTINCT week FROM games WHERE season = ? ORDER BY week", (season,)
    ).fetchall()
    weeks = [r["week"] for r in all_weeks]
    if week is None:
        week = current_week if current_week in weeks else (weeks[0] if weeks else 1)

    phase = phase_for(week)

    return render_template(
        "index.html",
        season=season,
        week=week,
        current_week=current_week,
        phase=phase,
        is_preseason=phase == PHASE_PRESEASON,
        week_label=week_label,
        week_title=week_title,
        games=get_week_games(g.db, season, week, g.user["id"]),
        ratings=get_team_ratings(g.db),
        scoreboard=get_scoreboard(g.db, season, g.user["id"], phase=phase),
        leaderboard=get_leaderboard(g.db, season, phase=phase),
        model_accuracy=get_model_accuracy(g.db, season, phase=phase),
        model_names=[m.name for m in get_models()],
        weeks=weeks,
        seasons=get_available_seasons(g.db),
        teams=NFL_TEAMS,
        user=g.user,
        is_admin=g.is_admin,
    )
```

Note the `week is None` change: previously it defaulted to `weeks[0]`, which with negative weeks would land on the Hall of Fame game when viewing a past season. It now prefers the current week when that week has games.

- [ ] **Step 2: Update the week nav**

In `elogim/templates/index.html`, replace the link text inside the week nav loop (line 80-81) so it reads:

```html
            <a href="/week/{{ w }}" class="{{ 'active' if w == week else '' }}">
                {{ week_label(w) }}
            </a>
```

- [ ] **Step 3: Replace the hardcoded section title**

In `elogim/templates/index.html`, replace the entire `{% if week <= 18 %}` … `{% endif %}` block (lines 103-115) with:

```html
                    {{ week_title(week) }}
```

- [ ] **Step 4: Label the leaderboard by phase**

In `elogim/templates/index.html`, replace the leaderboard heading (line 293):

```html
                <div class="section-title">
                    {{ "Preseason Leaderboard" if is_preseason else "Leaderboard" }}
                </div>
                {% if is_preseason %}
                <p class="login-hint">Preseason picks score here only — they don't
                   carry into the regular season, and preseason results never move
                   team Elo ratings.</p>
                {% endif %}
```

- [ ] **Step 5: Widen the add-game week bounds**

In `elogim/templates/index.html`, line 369, change the week input bounds:

```html
                            <input type="number" name="week" value="{{ week }}" min="-4" max="23"
```

- [ ] **Step 6: Verify by running the app**

Run:

```bash
ELOGIM_DEBUG=0 python -c "
from elogim.app import app
from elogim.data import init_db
init_db()
app.config['TESTING'] = True
with app.test_client() as c:
    with c.session_transaction() as s:
        from elogim.data import get_db, get_or_create_user
        db = get_db(); s['user_id'] = get_or_create_user(db, 'smoke')['id']; db.close()
    r = c.get('/')
    print('status:', r.status_code)
    assert r.status_code == 200, r.data[:500]
print('render OK')
"
```

Expected: `status: 200` then `render OK`.

- [ ] **Step 7: Run the full suite and commit**

Run: `pytest tests/ -v`
Expected: PASS

```bash
git add elogim/app.py elogim/templates/index.html
git commit -m "Render preseason weeks and label the preseason leaderboard"
```

---

### Task 7: Player roster and 4-digit codes in the data layer

Replaces the PIN helpers with code helpers, constrains codes to exactly 4 digits, and adds failed-attempt lockout columns.

**Files:**
- Modify: `elogim/data.py` (schema ~line 129, `_migrate_sqlite` ~line 226, `init_db` ~line 236, PIN helpers ~lines 278-306)
- Test: `tests/test_auth.py` (rewrite)

**Interfaces:**
- Consumes: nothing from earlier tasks
- Produces:
  - `CODE_RE` — compiled `^\d{4}$`
  - `MAX_FAILED_ATTEMPTS = 10`, `LOCKOUT_MINUTES = 15`
  - `set_user_code(db, user_id: int, code: str) -> None`
  - `verify_user_code(user: dict, code: str) -> bool`
  - `create_player(db, username: str, code: str) -> dict`
  - `list_players(db) -> list[dict]` — each with `id`, `username`, `locked` (bool)
  - `authenticate(db, username: str, code: str) -> dict` — returns the user or raises `ValueError`
  - `unlock_user(db, username: str) -> bool`

- [ ] **Step 1: Write the failing test**

Replace `tests/test_auth.py` entirely:

```python
"""Tests for roster-based sign-in: 4-digit codes, lockout, and admin actions.

Runs against SQLite by default. Set TEST_DATABASE_URL to a PostgreSQL URL
to run the same suite against Postgres (as used on Render + Neon).
"""

import os

import pytest

import elogim.data as data
from elogim.data import (
    MAX_FAILED_ATTEMPTS,
    authenticate,
    create_player,
    get_db,
    init_db,
    list_players,
    set_user_code,
    unlock_user,
    verify_user_code,
)

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "")

ALL_TABLES = ["picks", "model_predictions", "elo_history", "games", "users", "settings", "teams"]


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


def _stored_hash(db, username):
    row = db.execute(
        "SELECT pin_hash FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    return row["pin_hash"] if row else None


# --- code storage ---

def test_code_is_hashed_not_plaintext(db):
    create_player(db, "alice", "1234")
    stored = _stored_hash(db, "alice")
    assert stored and "1234" not in stored


def test_verify_code(db):
    alice = create_player(db, "alice", "1234")
    alice = db.execute("SELECT * FROM users WHERE id = ?", (alice["id"],)).fetchone()
    assert verify_user_code(dict(alice), "1234")
    assert not verify_user_code(dict(alice), "9999")


@pytest.mark.parametrize("bad", ["123", "12345", "abcd", "12a4", "", "12 4"])
def test_non_four_digit_codes_rejected(db, bad):
    alice = create_player(db, "alice", "1234")
    with pytest.raises(ValueError):
        set_user_code(db, alice["id"], bad)


def test_create_player_rejects_duplicate_name(db):
    create_player(db, "alice", "1234")
    with pytest.raises(ValueError):
        create_player(db, "ALICE", "5678")


def test_list_players(db):
    create_player(db, "bob", "1111")
    create_player(db, "alice", "2222")
    names = [p["username"] for p in list_players(db)]
    assert names == ["alice", "bob"]   # sorted case-insensitively
    assert all(p["locked"] is False for p in list_players(db))


# --- authentication ---

def test_authenticate_success(db):
    create_player(db, "alice", "1234")
    user = authenticate(db, "alice", "1234")
    assert user["username"] == "alice"


def test_authenticate_wrong_code_raises(db):
    create_player(db, "alice", "1234")
    with pytest.raises(ValueError):
        authenticate(db, "alice", "9999")


def test_authenticate_unknown_name_raises_and_creates_nothing(db):
    with pytest.raises(ValueError):
        authenticate(db, "nobody", "1234")
    count = db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
    assert count == 0


def test_lockout_after_max_failed_attempts(db):
    create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")

    # Even the correct code is refused while locked.
    with pytest.raises(ValueError, match="[Tt]oo many"):
        authenticate(db, "alice", "1234")


def test_successful_signin_resets_failed_attempts(db):
    create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS - 1):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    authenticate(db, "alice", "1234")
    row = db.execute("SELECT failed_attempts FROM users WHERE username = ?", ("alice",)).fetchone()
    assert row["failed_attempts"] == 0


def test_unlock_user(db):
    create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    assert unlock_user(db, "alice")
    assert authenticate(db, "alice", "1234")["username"] == "alice"
    assert not unlock_user(db, "nobody")


def test_setting_a_code_clears_the_lockout(db):
    alice = create_player(db, "alice", "1234")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "alice", "9999")
    set_user_code(db, alice["id"], "4321")
    assert authenticate(db, "alice", "4321")["username"] == "alice"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_auth.py -v`
Expected: FAIL with `ImportError: cannot import name 'MAX_FAILED_ATTEMPTS' from 'elogim.data'`

- [ ] **Step 3: Add the schema columns**

In `elogim/data.py`, in `_schema_statements()`, replace the `users` table definition:

```python
        f"""CREATE TABLE IF NOT EXISTS users (
            id {id_pk},
            username {username_col},
            created_at TEXT NOT NULL DEFAULT {now_default},
            pin_hash TEXT,
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT
        )""",
```

In `_migrate_sqlite`, replace the `user_cols` block at the end:

```python
    user_cols = {row[1] for row in db.execute("PRAGMA table_info(users)").fetchall()}
    if user_cols:
        for col, defn in [
            ("pin_hash", "TEXT"),
            ("failed_attempts", "INTEGER NOT NULL DEFAULT 0"),
            ("locked_until", "TEXT"),
        ]:
            if col not in user_cols:
                db.execute(f"ALTER TABLE users ADD COLUMN {col} {defn}")
```

In `init_db`, replace the Postgres migration line:

```python
    if is_postgres():
        db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS pin_hash TEXT")
        db.execute(
            "ALTER TABLE users ADD COLUMN IF NOT EXISTS failed_attempts INTEGER NOT NULL DEFAULT 0"
        )
        db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS locked_until TEXT")
    else:
        _migrate_sqlite(db)
```

- [ ] **Step 4: Replace the PIN helpers with code helpers**

In `elogim/data.py`, add near `USERNAME_RE` at the top:

```python
CODE_RE = re.compile(r"^\d{4}$")

MAX_FAILED_ATTEMPTS = 10
LOCKOUT_MINUTES = 15
```

Delete `set_user_pin`, `verify_user_pin`, and `clear_user_pin` (lines 278-305) and put these in their place:

```python
def set_user_code(db, user_id: int, code: str) -> None:
    """Hash and store a player's 4-digit code, clearing any lockout."""
    from werkzeug.security import generate_password_hash

    if not CODE_RE.match(code or ""):
        raise ValueError("Code must be exactly 4 digits.")
    db.execute(
        """UPDATE users SET pin_hash = ?, failed_attempts = 0, locked_until = NULL
           WHERE id = ?""",
        (generate_password_hash(code), user_id),
    )
    db.commit()


def verify_user_code(user: dict, code: str) -> bool:
    from werkzeug.security import check_password_hash

    return bool(user.get("pin_hash")) and check_password_hash(user["pin_hash"], code)


def create_player(db, username: str, code: str) -> dict:
    """Create a roster entry. Raises ValueError on a bad name, a bad code,
    or a name that already exists."""
    username = username.strip()
    if not USERNAME_RE.match(username):
        raise ValueError("Name must be 1-24 characters: letters, numbers, spaces, . _ -")
    if not CODE_RE.match(code or ""):
        raise ValueError("Code must be exactly 4 digits.")

    existing = db.execute(
        "SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    if existing is not None:
        raise ValueError(f"{username} is already on the roster.")

    row = db.execute(
        "INSERT INTO users (username) VALUES (?) RETURNING *", (username,)
    ).fetchone()
    db.commit()
    set_user_code(db, row["id"], code)
    return dict(row)


def _is_locked(user: dict) -> bool:
    locked_until = user.get("locked_until")
    if not locked_until:
        return False
    try:
        return datetime.now(timezone.utc) < datetime.fromisoformat(locked_until)
    except (ValueError, TypeError):
        return False


def list_players(db) -> list[dict]:
    """The roster, for the sign-in name picker and the admin panel."""
    rows = db.execute(
        "SELECT id, username, failed_attempts, locked_until FROM users ORDER BY LOWER(username)"
    ).fetchall()
    return [
        {"id": r["id"], "username": r["username"], "locked": _is_locked(dict(r))}
        for r in rows
    ]


def authenticate(db, username: str, code: str) -> dict:
    """Verify a roster name and 4-digit code.

    Never creates accounts — an unknown name is an error, so nobody can typo
    themselves onto the roster. Raises ValueError on any failure.
    """
    row = db.execute(
        "SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (username.strip(),)
    ).fetchone()
    if row is None:
        raise ValueError("That name isn't on the roster.")
    user = dict(row)

    if _is_locked(user):
        raise ValueError(f"Too many wrong codes. Try again in {LOCKOUT_MINUTES} minutes.")

    if not verify_user_code(user, code):
        attempts = (user.get("failed_attempts") or 0) + 1
        locked_until = None
        if attempts >= MAX_FAILED_ATTEMPTS:
            locked_until = (
                datetime.now(timezone.utc) + timedelta(minutes=LOCKOUT_MINUTES)
            ).isoformat()
        db.execute(
            "UPDATE users SET failed_attempts = ?, locked_until = ? WHERE id = ?",
            (attempts, locked_until, user["id"]),
        )
        db.commit()
        raise ValueError("Wrong code.")

    db.execute(
        "UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE id = ?",
        (user["id"],),
    )
    db.commit()
    return user


def unlock_user(db, username: str) -> bool:
    """Clear a lockout. Returns False if no such player exists."""
    row = db.execute(
        """UPDATE users SET failed_attempts = 0, locked_until = NULL
           WHERE LOWER(username) = LOWER(?) RETURNING id""",
        (username.strip(),),
    ).fetchone()
    db.commit()
    return row is not None
```

Change the datetime import at the top of `data.py` to include `timedelta`:

```python
from datetime import datetime, timedelta, timezone
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `pytest tests/test_auth.py -v`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add elogim/data.py tests/test_auth.py
git commit -m "Add roster-based auth with 4-digit codes and lockout"
```

---

### Task 8: Sign-in flow and admin roster panel

**Files:**
- Modify: `elogim/app.py` (`login` ~line 109, `do_reset_pin` ~line 402, `INVITE_CODE` ~line 55, imports ~line 17)
- Modify: `elogim/templates/login.html` (rewrite)
- Modify: `elogim/templates/index.html` (append the Players panel to the admin area)
- Modify: `tests/test_multiuser.py` (login helper)
- Test: `tests/test_auth.py` (append route tests)

**Interfaces:**
- Consumes: `authenticate`, `create_player`, `list_players`, `set_user_code`, `unlock_user` from Task 7
- Produces: routes `GET/POST /login`, `POST /players/add`, `POST /players/set-code`, `POST /players/unlock`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_auth.py`:

```python
@pytest.fixture
def client(db):
    from elogim.app import app

    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _login(client, username, code):
    return client.post("/login", data={"username": username, "code": code})


def test_login_page_lists_roster(client, db):
    create_player(db, "alice", "1234")
    resp = client.get("/login")
    assert resp.status_code == 200
    assert b"alice" in resp.data


def test_login_page_has_no_invite_code_field(client, db):
    resp = client.get("/login")
    assert b"invite_code" not in resp.data


def test_correct_code_signs_in(client, db):
    create_player(db, "alice", "1234")
    resp = _login(client, "alice", "1234")
    assert resp.status_code == 302
    with client.session_transaction() as sess:
        assert "user_id" in sess


def test_wrong_code_rejected(client, db):
    create_player(db, "alice", "1234")
    resp = _login(client, "alice", "9999")
    assert resp.status_code == 200
    with client.session_transaction() as sess:
        assert "user_id" not in sess


def test_unknown_name_does_not_create_account(client, db):
    resp = _login(client, "mallory", "1234")
    assert resp.status_code == 200
    assert db.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"] == 0


def test_admin_can_add_player(client, db):
    create_player(db, "alice", "1234")
    _login(client, "alice", "1234")
    resp = client.post("/players/add", data={"username": "bob", "code": "5678"})
    assert resp.status_code == 302
    assert authenticate(db, "bob", "5678")["username"] == "bob"


def test_admin_can_reset_a_code(client, db):
    create_player(db, "alice", "1234")
    create_player(db, "bob", "5678")
    _login(client, "alice", "1234")
    resp = client.post("/players/set-code", data={"username": "bob", "code": "4321"})
    assert resp.status_code == 302
    assert authenticate(db, "bob", "4321")["username"] == "bob"


def test_admin_can_unlock_a_player(client, db):
    create_player(db, "alice", "1234")
    create_player(db, "bob", "5678")
    for _ in range(MAX_FAILED_ATTEMPTS):
        with pytest.raises(ValueError):
            authenticate(db, "bob", "0000")
    _login(client, "alice", "1234")
    resp = client.post("/players/unlock", data={"username": "bob"})
    assert resp.status_code == 302
    assert authenticate(db, "bob", "5678")["username"] == "bob"


def test_anonymous_request_redirects_to_login(client, db):
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/login" in resp.headers["Location"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_auth.py -v`
Expected: FAIL — `/login` still expects a `pin` field and `/players/add` returns 404.

- [ ] **Step 3: Rewrite the login route**

In `elogim/app.py`, update the import block from `elogim.data` — remove `clear_user_pin`, `set_user_pin`, `verify_user_pin`, and `get_or_create_user`; add `authenticate`, `create_player`, `list_players`, `set_user_code`, `unlock_user`.

Delete the `INVITE_CODE` definition (line 55) and its comment.

Add the session lifetime as app-level configuration, directly below the `app.secret_key` block near line 52 (it is configuration, not something to set per-request):

```python
# Family devices stay signed in — the 4-digit code is the only gate, and
# re-entering it on every visit is exactly the friction this replaces.
app.permanent_session_lifetime = timedelta(days=365)
```

and add `from datetime import timedelta` to the imports at the top of `app.py`.

Replace the `login` route (lines 109-134):

```python
@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    db = get_db()
    try:
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            code = request.form.get("code", "")
            try:
                user = authenticate(db, username, code)
                session["user_id"] = user["id"]
                session.permanent = True
                return redirect(url_for("index"))
            except ValueError as e:
                error = str(e)

        return render_template(
            "login.html",
            error=error,
            players=list_players(db),
            selected=request.args.get("name") or request.form.get("username", ""),
        )
    finally:
        db.close()
```

- [ ] **Step 4: Replace the reset-pin route with the roster routes**

In `elogim/app.py`, delete `do_reset_pin` (lines 402-409) and add:

```python
@app.route("/players/add", methods=["POST"])
def do_add_player():
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    try:
        create_player(g.db, request.form.get("username", ""), request.form.get("code", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/players/set-code", methods=["POST"])
def do_set_code():
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    username = request.form.get("username", "").strip()
    row = g.db.execute(
        "SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (username,)
    ).fetchone()
    if row is None:
        return jsonify({"error": "No such player"}), 404
    try:
        set_user_code(g.db, row["id"], request.form.get("code", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return redirect(url_for("index"))


@app.route("/players/unlock", methods=["POST"])
def do_unlock_player():
    if not g.is_admin:
        return jsonify({"error": "Admin only"}), 403
    if not unlock_user(g.db, request.form.get("username", "")):
        return jsonify({"error": "No such player"}), 404
    return redirect(url_for("index"))
```

- [ ] **Step 5: Pass the roster into the main page**

In `elogim/app.py`, add one argument to the `render_template` call in `_render_week`:

```python
        players=list_players(g.db),
```

- [ ] **Step 6: Rewrite the login template**

Replace `elogim/templates/login.html` entirely. Keep the existing `<head>` (lines 1-12) exactly as it is, and replace the `<body>`:

```html
<body class="login-page">
    <div class="container login-container">
        <header class="topbar">
            <div class="brand">
                <h1>N<span>4</span>L</h1>
                <div class="subtitle">National Forecasting League</div>
            </div>
        </header>

        <div class="login-card">
            {% if error %}
            <div class="login-error">{{ error }}</div>
            {% endif %}

            {% if selected %}
            <h2>Hi, {{ selected }}</h2>
            <p class="login-hint">Enter your 4-digit code.</p>
            <form method="POST" action="/login">
                <input type="hidden" name="username" value="{{ selected }}">
                <input type="password" name="code" inputmode="numeric" pattern="[0-9]{4}"
                       maxlength="4" placeholder="････" autocomplete="current-password"
                       autofocus required>
                <button type="submit" class="btn btn-primary">Let's Go</button>
            </form>
            <p class="login-hint"><a href="/login">Not {{ selected }}?</a></p>
            {% elif players %}
            <h2>Who's picking?</h2>
            <p class="login-hint">Tap your name.</p>
            <div class="player-picker">
                {% for p in players %}
                <a class="btn btn-secondary" href="/login?name={{ p.username|urlencode }}">
                    {{ p.username }}
                </a>
                {% endfor %}
            </div>
            {% else %}
            <h2>No players yet</h2>
            <p class="login-hint">Nobody's on the roster. Add the first player with
               <code>python -m elogim.roster "Your Name" 1234</code>, then reload.</p>
            {% endif %}
        </div>
    </div>
</body>
```

- [ ] **Step 7: Add the Players panel to the main page**

In `elogim/templates/index.html`, inside the existing admin-only area (the same `{% if is_admin %}` region as the add-game form near line 360), add:

```html
                    <div class="section-title">Players</div>
                    <form method="POST" action="/players/add" class="week-actions">
                        <input type="text" name="username" placeholder="Name" maxlength="24" required>
                        <input type="text" name="code" inputmode="numeric" pattern="[0-9]{4}"
                               maxlength="4" placeholder="4-digit code" required>
                        <button type="submit" class="btn btn-secondary">Add Player</button>
                    </form>
                    <table class="ratings-table">
                        <tbody>
                        {% for p in players %}
                        <tr>
                            <td>{{ p.username }}{% if p.locked %} <span class="rank-delta down">locked</span>{% endif %}</td>
                            <td>
                                <form method="POST" action="/players/set-code" style="display:inline">
                                    <input type="hidden" name="username" value="{{ p.username }}">
                                    <input type="text" name="code" inputmode="numeric" pattern="[0-9]{4}"
                                           maxlength="4" placeholder="new code" required style="width:6rem">
                                    <button type="submit" class="btn btn-sm btn-secondary">Set</button>
                                </form>
                                {% if p.locked %}
                                <form method="POST" action="/players/unlock" style="display:inline">
                                    <input type="hidden" name="username" value="{{ p.username }}">
                                    <button type="submit" class="btn btn-sm btn-secondary">Unlock</button>
                                </form>
                                {% endif %}
                            </td>
                        </tr>
                        {% endfor %}
                        </tbody>
                    </table>
```

- [ ] **Step 8: Confirm `test_multiuser.py` needs no changes**

Verified on 2026-08-17: `tests/test_multiuser.py` exercises the data layer directly and never posts to `/login` or uses a Flask test client, so the auth rewrite does not touch it. It does import `get_or_create_user`, which stays in `data.py` — only the *login route* stops calling it.

Confirm nothing has drifted:

```bash
grep -n "test_client\|/login\|pin" tests/test_multiuser.py
```

Expected: no matches other than the docstring on line 183. If a match does appear, replace that sign-in with `create_player(db, name, "1234")` followed by `client.post("/login", data={"username": name, "code": "1234"})`.

- [ ] **Step 9: Run the full suite**

Run: `pytest tests/ -v`
Expected: PASS

- [ ] **Step 10: Commit**

```bash
git add elogim/app.py elogim/templates/login.html elogim/templates/index.html tests/test_auth.py tests/test_multiuser.py
git commit -m "Replace PIN sign-in with roster picker and 4-digit code"
```

---

### Task 9: Roster bootstrap CLI and deploy notes

The first player cannot be created through the admin panel, because reaching the panel requires being signed in. This is the way in on a fresh deploy, and the recovery hatch if every account is locked out.

**Files:**
- Create: `elogim/roster.py`
- Modify: `DEPLOY.md`
- Test: `tests/test_auth.py` (append)

**Interfaces:**
- Consumes: `create_player`, `set_user_code`, `list_players` from Task 7
- Produces: `python -m elogim.roster <name> <code>` and `python -m elogim.roster --list`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_auth.py`:

```python
def test_roster_cli_creates_player(db, capsys):
    from elogim.roster import main

    assert main(["alice", "1234"]) == 0
    assert authenticate(db, "alice", "1234")["username"] == "alice"


def test_roster_cli_resets_existing_player(db):
    from elogim.roster import main

    create_player(db, "alice", "1234")
    assert main(["alice", "4321"]) == 0
    assert authenticate(db, "alice", "4321")["username"] == "alice"


def test_roster_cli_rejects_bad_code(db):
    from elogim.roster import main

    assert main(["alice", "12"]) == 1
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_auth.py -k roster -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'elogim.roster'`

- [ ] **Step 3: Write the implementation**

Create `elogim/roster.py`:

```python
"""Roster bootstrap: create a player or reset a code from the command line.

The admin panel can only be reached by someone already signed in, so this is
how the first player gets onto a fresh deployment — and how anyone gets back
in if every account is locked out.

    python -m elogim.roster "Alex" 1234     # create, or reset an existing code
    python -m elogim.roster --list          # show the roster
"""

import sys

from elogim.data import create_player, get_db, init_db, list_players, set_user_code


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv

    init_db()
    db = get_db()
    try:
        if argv and argv[0] == "--list":
            for p in list_players(db):
                print(f"{p['username']}{'  [locked]' if p['locked'] else ''}")
            return 0

        if len(argv) != 2:
            print(__doc__)
            return 1

        name, code = argv
        row = db.execute(
            "SELECT id FROM users WHERE LOWER(username) = LOWER(?)", (name.strip(),)
        ).fetchone()
        try:
            if row is None:
                create_player(db, name, code)
                print(f"Created {name.strip()}.")
            else:
                set_user_code(db, row["id"], code)
                print(f"Reset the code for {name.strip()}.")
        except ValueError as e:
            print(f"Error: {e}")
            return 1
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/ -v`
Expected: PASS

- [ ] **Step 5: Document the deploy steps**

Append to `DEPLOY.md`:

```markdown
## Roster setup (after the login change)

Sign-in is a shared link plus a per-player 4-digit code. There is no invite
code and no self-signup — players are created by an admin.

`ELOGIM_INVITE_CODE` is no longer read and can be removed from the Render
environment.

Existing accounts keep their picks, but their old PINs may be longer than four
digits and the sign-in form only accepts four. **Set a 4-digit code for every
existing player before the first live slate:**

```bash
# On the host (or locally with DATABASE_URL pointed at Neon)
python -m elogim.roster --list
python -m elogim.roster "Alex" 1234
```

Then add everyone else from the Players panel on the main page.
```

- [ ] **Step 6: Commit**

```bash
git add elogim/roster.py DEPLOY.md tests/test_auth.py
git commit -m "Add roster bootstrap CLI and document the deploy steps"
```

---

### Task 10: End-to-end verification against live ESPN

No new code — this is the gate before the Aug 20 slate.

**Files:** none

- [ ] **Step 1: Run the whole suite on SQLite**

Run: `pytest tests/ -v`
Expected: PASS, no skips

- [ ] **Step 2: Run the whole suite on Postgres**

Run: `TEST_DATABASE_URL=postgresql://... pytest tests/ -v` using a **scratch** database — the fixture drops every table. Never point this at the production Neon branch.
Expected: PASS

- [ ] **Step 3: Sync live preseason data into a scratch SQLite database**

```bash
ELOGIM_DB=/tmp/preseason-check.db python -c "
from elogim.data import init_db, get_db, get_team_ratings
from elogim.espn import sync_week
from elogim.weeks import week_title

init_db()
db = get_db()
before = {t['abbr']: t['elo'] for t in get_team_ratings(db)}

for internal in (-3, -2, -1):
    print(week_title(internal), sync_week(db, 2026, internal, season_type=1))

from elogim.app import _update_elo_for_completed
_update_elo_for_completed(db, 2026, -3)

after = {t['abbr']: t['elo'] for t in get_team_ratings(db)}
changed = {k: (before[k], after[k]) for k in before if before[k] != after[k]}
print('teams whose Elo moved:', changed)
assert not changed, 'preseason must not move Elo'
print('OK: preseason synced, Elo untouched')
"
```

Expected: three sync summaries with non-zero `inserted` counts, then `OK: preseason synced, Elo untouched`.

- [ ] **Step 4: Confirm the completed preseason weeks scored separately**

```bash
ELOGIM_DB=/tmp/preseason-check.db python -c "
from elogim.data import get_db, get_leaderboard
from elogim.weeks import PHASE_PRESEASON, PHASE_REGULAR
db = get_db()
n_pre = db.execute('SELECT COUNT(*) AS c FROM games WHERE season_type = 1').fetchone()['c']
n_reg = db.execute('SELECT COUNT(*) AS c FROM games WHERE season_type >= 2').fetchone()['c']
print('preseason games:', n_pre, ' regular games:', n_reg)
print('regular board:', get_leaderboard(db, 2026, phase=PHASE_REGULAR))
print('preseason board:', get_leaderboard(db, 2026, phase=PHASE_PRESEASON))
"
```

Expected: a non-zero preseason game count, zero regular games, and both boards empty (no players in the scratch DB).

- [ ] **Step 5: Clean up and commit nothing**

```bash
rm -f /tmp/preseason-check.db /tmp/preseason-check.db-wal /tmp/preseason-check.db-shm
```

- [ ] **Step 6: Deploy checklist**

- [ ] Merge `preseason-and-magic-links` into `main`
- [ ] Confirm Render redeploys and `/health` returns `{"ok": true}`
- [ ] Run `python -m elogim.roster "Alex" <code>` against the production `DATABASE_URL`
- [ ] Sign in, add each family member from the Players panel, and note their codes
- [ ] Press **Sync ESPN** to pull preseason weeks −3…−1
- [ ] Confirm the Elo Power Rankings still show SEA on top around 1670 — unchanged
- [ ] Text the link to the family before Thursday Aug 20

---

## Notes for the implementer

- **The branch is `preseason-and-magic-links`.** The name predates the design change to a shared link plus code; it is only a branch name and does not need renaming.
- **Do not run `seed_2026.py` against Postgres.** It uses SQLite-only `INSERT OR REPLACE`. Real data comes from the Sync ESPN flow.
- **`ELOGIM_ADMIN_USERS` is unset in tests**, so `g.is_admin` is true for every user (`app.py:99`). That is why the admin-route tests can sign in as `alice` and immediately add players.
- **Preseason weeks are negative**, so any new query that scopes by season must also scope by `season_type` or it will silently mix phases. Task 3's `phase_clause` is the shared helper for this.
