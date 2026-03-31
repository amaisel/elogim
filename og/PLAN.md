# NFL Elo Game — Build Plan

Personal recreation of FiveThirtyEight's NFL Elo prediction game.
Flask web app, multi-player (friends), auto-fetched data, extensible model architecture.

---

## Phase 1: Core Elo Engine

Rewrite the existing 538 Elo logic into a clean, testable Python module.

- **`elo/engine.py`** — Pure Elo math (no I/O)
  - `expected_win_prob(elo_a, elo_b, hfa=65, neutral=False)` → float
  - `margin_of_victory_mult(point_diff, elo_winner, elo_loser)` → float
  - `elo_update(elo_a, elo_b, result, score_a, score_b, k=20, hfa=65, neutral=False)` → (new_elo_a, new_elo_b)
  - `elo_to_spread(elo_diff)` → float (divide by 25)
  - `season_revert(elo, mean=1505, revert_fraction=1/3)` → float
- **`elo/models.py`** — Model abstraction layer
  - `BaseModel` ABC with `.predict(game) → prob` and `.update(game, result)`
  - `Elo538Model(BaseModel)` — faithful 538 clone (K=20, HFA=65, MOV, season revert)
  - Easy to subclass later: QB-adjusted Elo, custom K, etc.
- **`tests/test_engine.py`** — Unit tests
  - Validate against 538's known outputs from `nfl_games.csv`
  - Edge cases: ties, neutral site, expansion teams, season boundaries

**Milestone:** `python -m pytest tests/` passes, engine reproduces 538's exact Elo values.

---

## Phase 2: Data Layer

Handle historical data + live game fetching.

- **`data/loader.py`** — Unified data interface
  - `load_historical()` → reads existing `nfl_games.csv` into standardized Game objects
  - `fetch_current_season(year)` → pulls schedule + results from `nflreadpy`
  - `merge_and_deduplicate(historical, current)` → combined dataset
  - Returns list of `Game` dataclass objects (standardized schema)
- **`data/models.py`** — Data models
  - `Game` dataclass: `date, season, week, team1, team2, score1, score2, elo_prob1, result1, neutral, playoff`
  - `Team` dataclass: `abbreviation, name, elo, season`
- **`data/teams.py`** — Team name/abbreviation mapping
  - Handle franchise relocations and name changes over time
  - Map between nflreadpy abbreviations ↔ 538 abbreviations
- **`data/initial_elos.csv`** — Keep the existing 538 initial Elos file

**Milestone:** Can load all games 1920–present, run Elo engine, get ratings for every team through the current week.

---

## Phase 3: Database + User System

Set up persistence for multi-player functionality.

- **SQLite via SQLAlchemy** (simple, no server needed, easy to migrate later)
- **Database models (`app/models.py`):**
  - `User` — id, username, email, password_hash, created_at
  - `League` — id, name, invite_code, created_by, season
  - `LeagueMember` — user_id, league_id, joined_at
  - `Pick` — id, user_id, league_id, game_id, prob (user's confidence %), created_at, locked_at
  - `GameCache` — cached game data from API (scores, schedule)
  - `EloRating` — team, season, week, elo (snapshot for historical lookups)
- **Auth:** Flask-Login with password hashing (werkzeug)
- **League system:**
  - Create league → generates invite code
  - Join league via code
  - Each league tracks its own leaderboard

**Milestone:** Can create account, create/join a league, data persists across restarts.

---

## Phase 4: Game Mechanics (The Fun Part)

The weekly pick-making flow and scoring system.

- **`app/game.py`** — Core game logic
  - `get_weekly_games(season, week)` → upcoming games with Elo predictions
  - `submit_pick(user, game, prob)` → save user's win probability prediction
  - `lock_picks(game)` → no changes after kickoff
  - `score_pick(pick, result)` → Brier-style: `25 - 100 * (predicted - actual)²`
  - Playoff games score double (×2 multiplier)
- **Pick rules:**
  - User sets a win probability (slider: 50%–99%) for the team they think wins
  - Picks lock at game kickoff time
  - Default = Elo's prediction if user doesn't pick (earns 0 net advantage)
- **Scoring:**
  - Points range: −75 to +25 per game
  - Season-long cumulative score
  - Compared against Elo baseline (your edge = your points − Elo's points)

**Milestone:** Can make picks for a week, scores calculate correctly after games finish.

---

## Phase 5: Flask Web App

The interface tying it all together.

- **`app/__init__.py`** — Flask app factory
- **`app/routes/`**
  - `auth.py` — login, register, logout
  - `game.py` — weekly picks page, submit picks
  - `league.py` — create/join league, league settings
  - `dashboard.py` — leaderboard, season standings, personal stats
  - `api.py` — JSON endpoints for dynamic updates (AJAX pick submission)
- **Templates (`app/templates/`):**
  - `base.html` — nav, layout (Bootstrap 5 for quick styling)
  - `picks.html` — weekly matchup cards with probability sliders
  - `leaderboard.html` — league standings table
  - `dashboard.html` — personal performance: cumulative score chart, pick history
  - `league.html` — league management, invite friends
- **Key UI elements:**
  - Matchup cards showing: teams, Elo ratings, Elo's predicted probability, spread
  - Slider or input to set your confidence percentage
  - Color-coded results (green = good pick, red = bad pick)
  - Running score comparison: You vs. Elo vs. friends

**Milestone:** Fully functional web app — register, join league, make picks, see leaderboard.

---

## Phase 6: Auto-Update + Polish

Keep data fresh and make it feel complete.

- **Score updater (`app/tasks.py`):**
  - Periodic job (cron or APScheduler) to fetch latest scores via nflreadpy
  - Auto-score completed games and update leaderboard
  - Update team Elo ratings after each game
- **Notifications:**
  - Remind users to make picks before games lock (optional email or in-app)
- **Stats & history:**
  - Historical Elo chart per team (all-time or season view)
  - User pick accuracy breakdown by week
  - Head-to-head comparisons between league members
- **Season management:**
  - Auto-detect new season, apply Elo reversion
  - Archive previous season standings

**Milestone:** App runs hands-off during the season — fetches scores, locks picks, updates standings automatically.

---

## Project Structure

```
nfl-elo-game/
├── app/
│   ├── __init__.py          # Flask app factory
│   ├── models.py            # SQLAlchemy models
│   ├── game.py              # Game/scoring logic
│   ├── tasks.py             # Background score updates
│   ├── routes/
│   │   ├── auth.py
│   │   ├── game.py
│   │   ├── league.py
│   │   ├── dashboard.py
│   │   └── api.py
│   ├── templates/
│   │   ├── base.html
│   │   ├── picks.html
│   │   ├── leaderboard.html
│   │   ├── dashboard.html
│   │   └── league.html
│   └── static/
│       ├── css/
│       └── js/
├── elo/
│   ├── __init__.py
│   ├── engine.py            # Pure Elo math
│   └── models.py            # Model abstraction (BaseModel, Elo538Model)
├── data/
│   ├── loader.py            # Data loading + API fetching
│   ├── models.py            # Game/Team dataclasses
│   ├── teams.py             # Team abbreviation mappings
│   ├── initial_elos.csv     # 538's starting Elos
│   └── nfl_games.csv        # Historical game data
├── tests/
│   ├── test_engine.py
│   ├── test_scoring.py
│   └── test_data.py
├── config.py                # App configuration
├── requirements.txt
├── eval.py                  # Legacy 538 evaluation script (kept for reference)
├── forecast.py              # Legacy 538 forecast (kept for reference)
├── util.py                  # Legacy 538 utilities (kept for reference)
└── PLAN.md
```

---

## Tech Stack

| Component       | Choice                     | Why                                      |
|----------------|----------------------------|------------------------------------------|
| Backend        | Flask                      | Lightweight, you know Python             |
| Database       | SQLite + SQLAlchemy        | Zero setup, easy to swap to Postgres     |
| Auth           | Flask-Login + Werkzeug     | Simple, battle-tested                    |
| Data source    | nflreadpy                  | Free, maintained, nflverse ecosystem     |
| Data fallback  | ESPN undocumented API      | Real-time scores if nflreadpy lags       |
| Frontend       | Jinja2 + Bootstrap 5 + JS | Fast to build, looks decent              |
| Task scheduler | APScheduler                | Background score fetching                |
| Testing        | pytest                     | Standard Python testing                  |

---

## Build Order

| Phase | What                        | Est. Effort |
|-------|-----------------------------|-------------|
| 1     | Core Elo engine + tests     | Day 1       |
| 2     | Data layer + nflreadpy      | Day 2       |
| 3     | Database + user/league      | Day 3       |
| 4     | Game mechanics + scoring    | Day 4       |
| 5     | Flask routes + templates    | Days 5-6    |
| 6     | Auto-update + polish        | Day 7       |

Start with Phase 1 — it's the foundation and the most fun to validate (does our engine match 538's numbers exactly?).
