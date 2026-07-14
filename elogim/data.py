"""NFL team data and schedule management using SQLite."""

import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from elogim.elo import INITIAL_ELO, regress_to_mean, update_ratings, win_probability, elo_spread

DB_PATH = Path(os.environ.get("ELOGIM_DB", Path(__file__).parent / "elogim.db"))

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,23}$")

NFL_TEAMS = {
    "ARI": {"name": "Arizona Cardinals", "conference": "NFC", "division": "West", "color": "#97233F"},
    "ATL": {"name": "Atlanta Falcons", "conference": "NFC", "division": "South", "color": "#A71930"},
    "BAL": {"name": "Baltimore Ravens", "conference": "AFC", "division": "North", "color": "#241773"},
    "BUF": {"name": "Buffalo Bills", "conference": "AFC", "division": "East", "color": "#00338D"},
    "CAR": {"name": "Carolina Panthers", "conference": "NFC", "division": "South", "color": "#0085CA"},
    "CHI": {"name": "Chicago Bears", "conference": "NFC", "division": "North", "color": "#0B162A"},
    "CIN": {"name": "Cincinnati Bengals", "conference": "AFC", "division": "North", "color": "#FB4F14"},
    "CLE": {"name": "Cleveland Browns", "conference": "AFC", "division": "North", "color": "#311D00"},
    "DAL": {"name": "Dallas Cowboys", "conference": "NFC", "division": "East", "color": "#041E42"},
    "DEN": {"name": "Denver Broncos", "conference": "AFC", "division": "West", "color": "#FB4F14"},
    "DET": {"name": "Detroit Lions", "conference": "NFC", "division": "North", "color": "#0076B6"},
    "GB": {"name": "Green Bay Packers", "conference": "NFC", "division": "North", "color": "#203731"},
    "HOU": {"name": "Houston Texans", "conference": "AFC", "division": "South", "color": "#03202F"},
    "IND": {"name": "Indianapolis Colts", "conference": "AFC", "division": "South", "color": "#002C5F"},
    "JAX": {"name": "Jacksonville Jaguars", "conference": "AFC", "division": "South", "color": "#006778"},
    "KC": {"name": "Kansas City Chiefs", "conference": "AFC", "division": "West", "color": "#E31837"},
    "LV": {"name": "Las Vegas Raiders", "conference": "AFC", "division": "West", "color": "#000000"},
    "LAC": {"name": "Los Angeles Chargers", "conference": "AFC", "division": "West", "color": "#0080C6"},
    "LAR": {"name": "Los Angeles Rams", "conference": "NFC", "division": "West", "color": "#003594"},
    "MIA": {"name": "Miami Dolphins", "conference": "AFC", "division": "East", "color": "#008E97"},
    "MIN": {"name": "Minnesota Vikings", "conference": "NFC", "division": "North", "color": "#4F2683"},
    "NE": {"name": "New England Patriots", "conference": "AFC", "division": "East", "color": "#002244"},
    "NO": {"name": "New Orleans Saints", "conference": "NFC", "division": "South", "color": "#D3BC8D"},
    "NYG": {"name": "New York Giants", "conference": "NFC", "division": "East", "color": "#0B2265"},
    "NYJ": {"name": "New York Jets", "conference": "AFC", "division": "East", "color": "#125740"},
    "PHI": {"name": "Philadelphia Eagles", "conference": "NFC", "division": "East", "color": "#004C54"},
    "PIT": {"name": "Pittsburgh Steelers", "conference": "AFC", "division": "North", "color": "#FFB612"},
    "SF": {"name": "San Francisco 49ers", "conference": "NFC", "division": "West", "color": "#AA0000"},
    "SEA": {"name": "Seattle Seahawks", "conference": "NFC", "division": "West", "color": "#002244"},
    "TB": {"name": "Tampa Bay Buccaneers", "conference": "NFC", "division": "South", "color": "#D50A0A"},
    "TEN": {"name": "Tennessee Titans", "conference": "AFC", "division": "South", "color": "#0C2340"},
    "WAS": {"name": "Washington Commanders", "conference": "NFC", "division": "East", "color": "#5A1414"},
}


def get_db() -> sqlite3.Connection:
    db = sqlite3.connect(str(DB_PATH))
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    return db


def init_db() -> None:
    db = get_db()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS teams (
            abbr TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            conference TEXT NOT NULL,
            division TEXT NOT NULL,
            elo REAL NOT NULL DEFAULT 1500
        );

        CREATE TABLE IF NOT EXISTS games (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            season INTEGER NOT NULL,
            week INTEGER NOT NULL,
            home_team TEXT NOT NULL REFERENCES teams(abbr),
            away_team TEXT NOT NULL REFERENCES teams(abbr),
            home_score INTEGER,
            away_score INTEGER,
            completed INTEGER NOT NULL DEFAULT 0,
            espn_id TEXT UNIQUE,
            kickoff TEXT,
            season_type INTEGER NOT NULL DEFAULT 2,
            neutral INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            game_id INTEGER NOT NULL REFERENCES games(id),
            picked_team TEXT NOT NULL REFERENCES teams(abbr),
            home_prob REAL NOT NULL DEFAULT 0.5,
            UNIQUE(user_id, game_id)
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS model_predictions (
            model_name TEXT NOT NULL,
            game_id INTEGER NOT NULL REFERENCES games(id),
            home_prob REAL NOT NULL,
            spread REAL,
            PRIMARY KEY (model_name, game_id)
        );

        CREATE TABLE IF NOT EXISTS elo_history (
            team TEXT NOT NULL REFERENCES teams(abbr),
            season INTEGER NOT NULL,
            week INTEGER NOT NULL,
            elo REAL NOT NULL,
            PRIMARY KEY (team, season, week)
        );
    """)

    # Migrate: add columns if missing (for existing databases)
    cols = {row[1] for row in db.execute("PRAGMA table_info(games)").fetchall()}
    for col, defn in [
        ("espn_id", "TEXT"),
        ("kickoff", "TEXT"),
        ("season_type", "INTEGER NOT NULL DEFAULT 2"),
        ("neutral", "INTEGER NOT NULL DEFAULT 0"),
        ("elo_applied", "INTEGER NOT NULL DEFAULT 0"),
    ]:
        if col not in cols:
            db.execute(f"ALTER TABLE games ADD COLUMN {col} {defn}")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_games_espn_id ON games(espn_id) WHERE espn_id IS NOT NULL"
    )

    # Migrate picks table: add home_prob if missing
    pick_cols = {row[1] for row in db.execute("PRAGMA table_info(picks)").fetchall()}
    if "home_prob" not in pick_cols:
        db.execute("ALTER TABLE picks ADD COLUMN home_prob REAL NOT NULL DEFAULT 0.5")

    # Migrate picks table from single-user (UNIQUE(game_id)) to multi-user.
    # SQLite can't alter constraints, so rebuild the table; any existing picks
    # are assigned to a "player1" user so local data survives the upgrade.
    if "user_id" not in pick_cols and pick_cols:
        old_picks = db.execute("SELECT game_id, picked_team, home_prob FROM picks").fetchall()
        db.execute("DROP TABLE picks")
        db.execute("""
            CREATE TABLE picks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id),
                game_id INTEGER NOT NULL REFERENCES games(id),
                picked_team TEXT NOT NULL REFERENCES teams(abbr),
                home_prob REAL NOT NULL DEFAULT 0.5,
                UNIQUE(user_id, game_id)
            )
        """)
        if old_picks:
            db.execute("INSERT OR IGNORE INTO users (username) VALUES ('player1')")
            legacy_id = db.execute(
                "SELECT id FROM users WHERE username = 'player1'"
            ).fetchone()["id"]
            for p in old_picks:
                db.execute(
                    "INSERT INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
                    (legacy_id, p["game_id"], p["picked_team"], p["home_prob"]),
                )

    # Games completed before the elo_applied column existed have already had
    # their Elo applied — mark them so sync doesn't re-apply.
    if "elo_applied" not in cols and cols:
        db.execute("UPDATE games SET elo_applied = 1 WHERE completed = 1")

    # Seed teams if empty
    existing = db.execute("SELECT COUNT(*) FROM teams").fetchone()[0]
    if existing == 0:
        for abbr, info in NFL_TEAMS.items():
            db.execute(
                "INSERT INTO teams (abbr, name, conference, division, elo) VALUES (?, ?, ?, ?, ?)",
                (abbr, info["name"], info["conference"], info["division"], INITIAL_ELO),
            )

    # Set default season
    row = db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()
    if not row:
        db.execute("INSERT INTO settings (key, value) VALUES ('current_season', '2026')")
        db.execute("INSERT INTO settings (key, value) VALUES ('current_week', '1')")

    db.commit()
    db.close()


def get_or_create_user(db: sqlite3.Connection, username: str) -> dict:
    """Look up a user by name (case-insensitive), creating them if new."""
    username = username.strip()
    if not USERNAME_RE.match(username):
        raise ValueError(
            "Username must be 1-24 characters: letters, numbers, spaces, . _ -"
        )
    row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if row is None:
        db.execute("INSERT INTO users (username) VALUES (?)", (username,))
        db.commit()
        row = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return dict(row)


def get_user(db: sqlite3.Connection, user_id: int) -> dict | None:
    row = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def get_current_season_week(db: sqlite3.Connection) -> tuple[int, int]:
    season = int(db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"])
    week = int(db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"])
    return season, week


def get_team_ratings(db: sqlite3.Connection) -> list[dict]:
    rows = db.execute("SELECT * FROM teams ORDER BY elo DESC").fetchall()
    return [dict(r) for r in rows]


def get_week_games(
    db: sqlite3.Connection, season: int, week: int, user_id: int | None = None
) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM games WHERE season = ? AND week = ? ORDER BY kickoff, id",
        (season, week),
    ).fetchall()
    games = []
    for row in rows:
        g = dict(row)
        home_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (g["home_team"],)).fetchone()["elo"]
        away_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (g["away_team"],)).fetchone()["elo"]
        is_neutral = bool(g.get("neutral", 0))
        g["home_elo"] = round(home_elo)
        g["away_elo"] = round(away_elo)
        g["home_prob"] = round(win_probability(home_elo, away_elo, is_neutral) * 100, 1)
        g["away_prob"] = round((1 - win_probability(home_elo, away_elo, is_neutral)) * 100, 1)
        g["spread"] = round(elo_spread(home_elo, away_elo, is_neutral), 1)
        g["elo_pick"] = g["home_team"] if g["home_prob"] > 50 else g["away_team"]
        g["is_neutral"] = is_neutral

        pick = None
        if user_id is not None:
            pick = db.execute(
                "SELECT picked_team, home_prob FROM picks WHERE game_id = ? AND user_id = ?",
                (g["id"], user_id),
            ).fetchone()
        g["user_pick"] = pick["picked_team"] if pick else None
        g["user_home_prob"] = pick["home_prob"] if pick else None

        # Once a game is locked, everyone's picks are public
        if is_game_locked(row):
            others = db.execute(
                """SELECT u.username, p.picked_team, p.home_prob
                   FROM picks p JOIN users u ON p.user_id = u.id
                   WHERE p.game_id = ? ORDER BY u.username COLLATE NOCASE""",
                (g["id"],),
            ).fetchall()
            g["all_picks"] = [dict(o) for o in others]
        else:
            g["all_picks"] = []

        g["home_name"] = NFL_TEAMS[g["home_team"]]["name"]
        g["away_name"] = NFL_TEAMS[g["away_team"]]["name"]
        g["home_color"] = NFL_TEAMS[g["home_team"]].get("color", "#000000")
        g["away_color"] = NFL_TEAMS[g["away_team"]].get("color", "#000000")
        g["locked"] = is_game_locked(g)

        if g.get("kickoff"):
            try:
                ko = datetime.fromisoformat(g["kickoff"].replace("Z", "+00:00"))
                g["kickoff_display"] = ko.strftime("%a %b %d, %I:%M %p")
            except (ValueError, TypeError):
                g["kickoff_display"] = None
        else:
            g["kickoff_display"] = None

        # Load model predictions
        preds = db.execute(
            "SELECT model_name, home_prob, spread FROM model_predictions WHERE game_id = ?",
            (g["id"],),
        ).fetchall()
        g["model_predictions"] = {
            row["model_name"]: {
                "home_prob": round(row["home_prob"] * 100, 1),
                "away_prob": round((1 - row["home_prob"]) * 100, 1),
                "spread": row["spread"],
            }
            for row in preds
        }

        games.append(g)
    return games


def is_game_locked(game) -> bool:
    """Check if a game is locked (past kickoff or completed)."""
    if game["completed"]:
        return True
    kickoff = game["kickoff"] if "kickoff" in game.keys() else None
    if kickoff:
        try:
            ko = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
            if datetime.now(timezone.utc) >= ko:
                return True
        except (ValueError, TypeError):
            pass
    return False


def make_pick(db: sqlite3.Connection, user_id: int, game_id: int, home_prob: float) -> None:
    """Record a probabilistic pick for a game by a specific user.

    Args:
        home_prob: User's predicted probability that the home team wins (0.0-1.0).
    """
    game = db.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    if not game:
        raise ValueError("Game not found")
    if is_game_locked(game):
        raise ValueError("Game is locked (past kickoff or completed)")
    if not 0.0 <= home_prob <= 1.0:
        raise ValueError("home_prob must be between 0.0 and 1.0")
    if get_user(db, user_id) is None:
        raise ValueError("User not found")

    picked_team = game["home_team"] if home_prob >= 0.5 else game["away_team"]
    db.execute(
        "INSERT OR REPLACE INTO picks (user_id, game_id, picked_team, home_prob) VALUES (?, ?, ?, ?)",
        (user_id, game_id, picked_team, home_prob),
    )
    db.commit()


def enter_score(db: sqlite3.Connection, game_id: int, home_score: int, away_score: int) -> None:
    game = db.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    if not game:
        raise ValueError("Game not found")

    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1, elo_applied = 1 WHERE id = ?",
        (home_score, away_score, game_id),
    )

    home_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (game["home_team"],)).fetchone()["elo"]
    away_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (game["away_team"],)).fetchone()["elo"]
    is_neutral = bool(game["neutral"]) if "neutral" in game.keys() else False
    new_home, new_away = update_ratings(home_elo, away_elo, home_score, away_score, is_neutral)

    db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_home, game["home_team"]))
    db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_away, game["away_team"]))
    db.commit()


def brier_points(prob: float, outcome: float) -> float:
    """538-style Brier points: 25 - 100*(prob - outcome)^2.

    Returns a value between -75 (100% confident and wrong) and +25 (100%
    confident and right).  A 50/50 pick scores 0.
    """
    return 25.0 - 100.0 * (prob - outcome) ** 2


def get_scoreboard(db: sqlite3.Connection, season: int, user_id: int | None = None) -> dict:
    """Get a user's scoring for the season using 538 Brier points."""
    games = db.execute(
        "SELECT g.*, p.picked_team, p.home_prob AS user_home_prob "
        "FROM games g LEFT JOIN picks p ON g.id = p.game_id AND p.user_id = ? "
        "WHERE g.season = ? AND g.completed = 1",
        (user_id, season),
    ).fetchall()

    user_points = 0.0
    user_correct = 0
    total = 0

    for g in games:
        if g["home_score"] is None:
            continue
        total += 1
        home_won = g["home_score"] > g["away_score"]
        outcome = 1.0 if home_won else 0.0
        winner = g["home_team"] if home_won else g["away_team"]

        if g["user_home_prob"] is not None:
            user_points += brier_points(g["user_home_prob"], outcome)
            if g["picked_team"] == winner:
                user_correct += 1

    return {
        "total_games": total,
        "user_correct": user_correct,
        "user_points": round(user_points, 1),
        "user_pct": round(user_correct / total * 100, 1) if total > 0 else 0,
    }


def get_leaderboard(db: sqlite3.Connection, season: int) -> list[dict]:
    """Rank all users by 538 Brier points for a season."""
    rows = db.execute(
        """SELECT u.id, u.username, p.home_prob, g.home_score, g.away_score
           FROM users u
           LEFT JOIN picks p ON p.user_id = u.id
           LEFT JOIN games g ON g.id = p.game_id
               AND g.season = ? AND g.completed = 1 AND g.home_score IS NOT NULL""",
        (season,),
    ).fetchall()

    stats: dict[int, dict] = {}
    for r in rows:
        s = stats.setdefault(
            r["id"],
            {"username": r["username"], "points": 0.0, "correct": 0, "picks": 0},
        )
        if r["home_score"] is None:
            continue
        home_won = r["home_score"] > r["away_score"]
        outcome = 1.0 if home_won else 0.0
        s["picks"] += 1
        s["points"] += brier_points(r["home_prob"], outcome)
        if (r["home_prob"] >= 0.5) == home_won:
            s["correct"] += 1

    board = sorted(stats.values(), key=lambda s: (-s["points"], s["username"].lower()))
    for s in board:
        s["points"] = round(s["points"], 1)
    return board


def advance_week(db: sqlite3.Connection) -> None:
    season, week = get_current_season_week(db)
    incomplete = db.execute(
        "SELECT COUNT(*) FROM games WHERE season = ? AND week = ? AND completed = 0",
        (season, week),
    ).fetchone()[0]
    if incomplete > 0:
        raise ValueError(f"Cannot advance: {incomplete} games still incomplete in week {week}")

    # Check if there are games in the next week
    next_week_games = db.execute(
        "SELECT COUNT(*) FROM games WHERE season = ? AND week = ?",
        (season, week + 1),
    ).fetchone()[0]

    if next_week_games > 0:
        db.execute("UPDATE settings SET value = ? WHERE key = 'current_week'", (str(week + 1),))
    else:
        # No more weeks in this season — advance to next season
        db.execute("UPDATE settings SET value = ? WHERE key = 'current_season'", (str(season + 1),))
        db.execute("UPDATE settings SET value = '1' WHERE key = 'current_week'")
        for team in db.execute("SELECT abbr, elo FROM teams").fetchall():
            new_elo = regress_to_mean(team["elo"])
            db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_elo, team["abbr"]))

    db.commit()


def snapshot_elo(db: sqlite3.Connection, season: int, week: int) -> None:
    """Store a snapshot of all team Elo ratings for historical tracking."""
    teams = db.execute("SELECT abbr, elo FROM teams").fetchall()
    for team in teams:
        db.execute(
            """INSERT OR REPLACE INTO elo_history (team, season, week, elo)
               VALUES (?, ?, ?, ?)""",
            (team["abbr"], season, week, team["elo"]),
        )
    db.commit()


def get_available_seasons(db: sqlite3.Connection) -> list[int]:
    """Get all seasons that have games in the database."""
    rows = db.execute(
        "SELECT DISTINCT season FROM games ORDER BY season DESC"
    ).fetchall()
    return [row["season"] for row in rows]


def add_game(db: sqlite3.Connection, season: int, week: int, home: str, away: str) -> int:
    cursor = db.execute(
        "INSERT INTO games (season, week, home_team, away_team) VALUES (?, ?, ?, ?)",
        (season, week, home, away),
    )
    db.commit()
    return cursor.lastrowid


def generate_sample_schedule(db: sqlite3.Connection, season: int) -> None:
    """Generate a sample Week 1 schedule for the given season."""
    week1_matchups = [
        ("KC", "BAL"),
        ("PHI", "GB"),
        ("SF", "NYJ"),
        ("DET", "LAR"),
        ("DAL", "CLE"),
        ("MIA", "JAX"),
        ("BUF", "ARI"),
        ("CIN", "NE"),
        ("HOU", "IND"),
        ("MIN", "NYG"),
        ("NO", "CAR"),
        ("PIT", "ATL"),
        ("SEA", "TB"),
        ("DEN", "LV"),
        ("LAC", "CHI"),
        ("WAS", "TEN"),
    ]
    for home, away in week1_matchups:
        add_game(db, season, 1, home, away)

    week2_matchups = [
        ("BAL", "KC"),
        ("GB", "PHI"),
        ("NYJ", "SF"),
        ("LAR", "DET"),
        ("CLE", "DAL"),
        ("JAX", "MIA"),
        ("ARI", "BUF"),
        ("NE", "CIN"),
        ("IND", "HOU"),
        ("NYG", "MIN"),
        ("CAR", "NO"),
        ("ATL", "PIT"),
        ("TB", "SEA"),
        ("LV", "DEN"),
        ("CHI", "LAC"),
        ("TEN", "WAS"),
    ]
    for home, away in week2_matchups:
        add_game(db, season, 2, home, away)
