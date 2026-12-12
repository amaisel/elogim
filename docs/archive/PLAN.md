# NFL Elo Game — Build Plan

Personal recreation of FiveThirtyEight's NFL Elo prediction game.
Flask web app, auto-fetched data, ready for the 2026–27 NFL season.

---

## What's Already Built

- **`elogim/elo.py`** — Core Elo math (win probability, MOV multiplier, update ratings, season reversion)
- **`elogim/data.py`** — SQLite schema, team roster, game/pick CRUD, scoreboard, week advancement
- **`elogim/app.py`** — Flask app with routes: weekly picks view, pick submission (AJAX), manual score entry, add game, generate sample schedule, advance week, Elo power rankings sidebar
- **`elogim/templates/index.html`** — Single-page dark-themed UI with matchup cards, pick badges, score entry forms, week nav
- **`elogim/static/style.css`** — Styling
- **`og/data/nfl_games.csv`** — FiveThirtyEight historical data (1920–2020 season only)

### What's Missing

1. **No live data** — schedules are hardcoded, scores entered manually
2. **Historical gap** — CSV ends at 2020; need 2021–2025 to have accurate current Elo ratings
3. **No kickoff times** — can't auto-lock picks before game start
4. **No background updates** — scores and Elo don't update automatically
5. **No playoff/Super Bowl support** — week nav caps at 18

---

## Phase 1: Backfill Historical Elo (2021–2025)

Bring Elo ratings up to date by replaying the 5 missing seasons.

- **`elogim/backfill.py`** — One-time bootstrap script
  - Use `nfl_data_py` to fetch schedules for 2021–2025 seasons
  - Replay every game through `elo.py` engine starting from 538's 2020 end-of-season Elos
  - Apply season reversion at each year boundary
  - Write final team Elo ratings into the SQLite `teams` table
  - Optionally store season-by-season Elo snapshots for historical charts later
- **Team abbreviation mapping** — `nfl_data_py` uses slightly different abbreviations (e.g. `LA` vs `LAR`, `OAK`→`LV`)
  - Add a mapping dict in `data.py` or a small `teams.py` helper

**Milestone:** `elogim` starts up with accurate 2025 end-of-season Elo ratings for all 32 teams.

**Dependency:** `nfl_data_py` added to `pyproject.toml`

---

## Phase 2: Live Schedule + Scores via ESPN API

Replace hardcoded schedules and manual score entry with real data.

- **`elogim/espn.py`** — ESPN API client (no auth required)
  - `fetch_week(season, week, season_type=2)` → list of game dicts
    - Endpoint: `site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard`
    - Params: `seasontype`, `week`, `dates` (year)
    - Returns: teams, kickoff datetime, venue, scores, game status (pre/in/post)
  - `sync_week(db, season, week)` → upsert games into SQLite
    - Insert new games, update scores for completed games
    - Map ESPN team abbreviations → our abbreviations
    - Store kickoff time (new `kickoff` column in `games` table)
  - `sync_scores(db, season, week)` → update only scores + completed status
    - Lighter call for periodic polling during game day
- **Schema changes to `games` table:**
  - Add `kickoff TEXT` — ISO datetime of game start
  - Add `espn_id TEXT UNIQUE` — ESPN's game ID for dedup
  - Add `season_type INTEGER DEFAULT 2` — 1=preseason, 2=regular, 3=postseason
- **New routes in `app.py`:**
  - `POST /sync` — trigger manual sync for current week
  - Remove `generate_sample_schedule` (replaced by real data)
  - Remove manual score entry form from template (scores come from ESPN)
  - Keep manual score entry route as fallback/override

**Milestone:** Click "Sync" and the current week's real NFL games appear with correct matchups and kickoff times. Completed games show real scores.

---

## Phase 3: Auto-Updating Scores + Pick Locking

Make the app hands-off on game days.

- **`elogim/tasks.py`** — Background job scheduler
  - Use `APScheduler` (or simple threading timer) to poll ESPN every 5 minutes on game days (Thu/Sun/Mon during season)
  - On each poll:
    1. Fetch current week scores
    2. For newly completed games: update scores, run Elo update, mark complete
    3. Auto-advance week when all games in the week are final
- **Pick locking:**
  - Compare current time against `kickoff` column
  - `make_pick()` rejects picks for games past kickoff
  - Template shows locked state (grayed out, no click handler)
  - Lock check is server-side (not just UI)
- **Current week detection:**
  - On sync, determine the current NFL week automatically based on today's date
  - Update `settings` table accordingly

**Milestone:** During game day, scores update automatically. Picks lock at kickoff. Week advances when all games are final.

**Dependency:** `apscheduler` added to `pyproject.toml`

---

## Phase 4: Postseason Support

The plan currently caps at week 18. Extend for playoffs and Super Bowl.

- **Week numbering:** weeks 19–22 for Wild Card, Divisional, Conference, Super Bowl
  - Or use `season_type=3` + playoff week numbers (ESPN uses both)
- **Neutral site flag:** Super Bowl is neutral (no home field advantage in Elo calc)
  - Add `neutral INTEGER DEFAULT 0` to `games` table
  - Wire into `update_ratings()` call (skip HFA when neutral)
- **Week nav:** extend to show playoff weeks when they exist
- **Scoring multiplier:** optional 2× for playoff picks (as originally planned)

**Milestone:** Full season through Super Bowl works end to end.

---

## Phase 5: Model Abstraction Layer

Make the engine pluggable so custom models can compete alongside the 538 Elo baseline.

- **`elogim/models.py`** — Model framework
  - `BaseModel` ABC with:
    - `.name` — display name (e.g. "538 Elo", "QB-Adjusted Elo")
    - `.predict(game) → float` — win probability for home team
    - `.update(game, result)` — update internal state after a game completes
    - `.season_reset()` — called at season boundary
  - `Elo538Model(BaseModel)` — wraps the existing `elo.py` engine, faithful 538 clone
  - Easy to subclass for custom models: adjusted K-factor, QB Elo, SRS hybrid, etc.
- **Multi-model predictions:**
  - Each game card shows predictions from all active models side by side
  - Scoreboard tracks accuracy per model across the season (user vs. each model)
  - Store per-model predictions at game time in `model_predictions(model_name, game_id, prob)`
    so accuracy is computed against what the model actually predicted, not current Elo
- **Schema changes:**
  - `model_predictions` table: `model_name TEXT, game_id INTEGER, home_prob REAL, spread REAL`
  - Run all active models on sync, store predictions before games kick off
- **Registration:**
  - Models register themselves at app startup
  - Config or CLI flag to enable/disable models
  - Default: just `Elo538Model`; custom models added by dropping a file into `elogim/models/`

**Milestone:** Can run multiple prediction models, compare their accuracy against each other and against the user's picks.

---

## Phase 6: Polish + Season Prep for 2026–27

Final cleanup and readiness for the September 2026 kickoff.

- **Season rollover:**
  - When 2026 season starts, auto-apply Elo reversion from 2025 finals
  - Detect via ESPN API when new season schedule is published (typically May)
- **Elo history table:**
  - Store weekly Elo snapshots: `elo_history(team, season, week, elo)`
  - Enables historical charts and "Elo at time of prediction" for scoreboard accuracy
- **UI improvements:**
  - Show kickoff time on game cards
  - Auto-refresh game cards during live games (JS polling or SSE)
  - Season selector for viewing past seasons
  - Better mobile layout
- **Reliability:**
  - Retry logic for ESPN API failures
  - Graceful degradation if API is down (show cached data)
  - Logging for sync operations

**Milestone:** App is fully operational and ready for Week 1 of the 2026 NFL season (Sept 2026).

---

## Project Structure (Current)

```
elogim/
├── elogim/
│   ├── __init__.py
│   ├── app.py              # Flask routes
│   ├── data.py             # SQLite schema + game/pick/team CRUD
│   ├── elo.py              # Elo math engine
│   ├── models.py           # Model abstraction layer (NEW)
│   ├── espn.py             # ESPN API client (NEW)
│   ├── backfill.py         # Historical Elo bootstrap (NEW)
│   ├── tasks.py            # Background score updater (NEW)
│   ├── elogim.db           # SQLite database (generated)
│   ├── initial_elos.csv    # 538's starting Elos
│   ├── templates/
│   │   └── index.html
│   └── static/
│       └── style.css
├── og/                     # Original 538 code + data (reference only)
│   ├── data/
│   │   └── nfl_games.csv   # Historical games 1920–2020
│   ├── eval.py
│   ├── forecast.py
│   └── util.py
├── tests/                  # (NEW)
│   ├── test_elo.py
│   ├── test_espn.py
│   └── test_scoring.py
├── pyproject.toml
├── PLAN.md
└── README.md
```

---

## Tech Stack

| Component       | Choice                     | Why                                      |
|----------------|----------------------------|------------------------------------------|
| Backend        | Flask                      | Lightweight, already in use              |
| Database       | SQLite (raw)               | Zero setup, already in use               |
| Elo engine     | Custom (`elo.py`)          | Already built, faithful 538 clone        |
| Historical data| `nfl_data_py`              | Fills 2021–2025 gap, nflverse ecosystem  |
| Live data      | ESPN scoreboard API        | Free, no auth, real-time scores          |
| Frontend       | Jinja2 + vanilla CSS/JS   | Already in use, no build step            |
| Task scheduler | APScheduler                | Background score polling                 |
| Testing        | pytest                     | Standard Python testing                  |

---

## Build Order

| Phase | What                              | Depends On |
|-------|-----------------------------------|------------|
| 1     | Backfill Elo from 2021–2025      | —          |
| 2     | ESPN API: schedule + scores       | —          |
| 3     | Auto-updating scores + pick locks | Phase 2    |
| 4     | Postseason support                | Phase 2    |
| 5     | Model abstraction layer           | Phase 1    |
| 6     | Polish + 2026–27 readiness       | All above  |

Phases 1 and 2 can be worked in parallel. Phase 1 is a one-time bootstrap;
Phase 2 is the ongoing live data pipeline. Phase 5 (models) can start any time
after Phase 1 since it builds on the Elo engine, but is most useful once live
data is flowing.
