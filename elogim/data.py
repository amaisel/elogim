"""NFL team data and schedule management using SQLite."""

import json
import sqlite3
from pathlib import Path

from elogim.elo import INITIAL_ELO, regress_to_mean, update_ratings, win_probability, elo_spread

DB_PATH = Path(__file__).parent / "elogim.db"

NFL_TEAMS = {
    "ARI": {"name": "Arizona Cardinals", "conference": "NFC", "division": "West"},
    "ATL": {"name": "Atlanta Falcons", "conference": "NFC", "division": "South"},
    "BAL": {"name": "Baltimore Ravens", "conference": "AFC", "division": "North"},
    "BUF": {"name": "Buffalo Bills", "conference": "AFC", "division": "East"},
    "CAR": {"name": "Carolina Panthers", "conference": "NFC", "division": "South"},
    "CHI": {"name": "Chicago Bears", "conference": "NFC", "division": "North"},
    "CIN": {"name": "Cincinnati Bengals", "conference": "AFC", "division": "North"},
    "CLE": {"name": "Cleveland Browns", "conference": "AFC", "division": "North"},
    "DAL": {"name": "Dallas Cowboys", "conference": "NFC", "division": "East"},
    "DEN": {"name": "Denver Broncos", "conference": "AFC", "division": "West"},
    "DET": {"name": "Detroit Lions", "conference": "NFC", "division": "North"},
    "GB": {"name": "Green Bay Packers", "conference": "NFC", "division": "North"},
    "HOU": {"name": "Houston Texans", "conference": "AFC", "division": "South"},
    "IND": {"name": "Indianapolis Colts", "conference": "AFC", "division": "South"},
    "JAX": {"name": "Jacksonville Jaguars", "conference": "AFC", "division": "South"},
    "KC": {"name": "Kansas City Chiefs", "conference": "AFC", "division": "West"},
    "LV": {"name": "Las Vegas Raiders", "conference": "AFC", "division": "West"},
    "LAC": {"name": "Los Angeles Chargers", "conference": "AFC", "division": "West"},
    "LAR": {"name": "Los Angeles Rams", "conference": "NFC", "division": "West"},
    "MIA": {"name": "Miami Dolphins", "conference": "AFC", "division": "East"},
    "MIN": {"name": "Minnesota Vikings", "conference": "NFC", "division": "North"},
    "NE": {"name": "New England Patriots", "conference": "AFC", "division": "East"},
    "NO": {"name": "New Orleans Saints", "conference": "NFC", "division": "South"},
    "NYG": {"name": "New York Giants", "conference": "NFC", "division": "East"},
    "NYJ": {"name": "New York Jets", "conference": "AFC", "division": "East"},
    "PHI": {"name": "Philadelphia Eagles", "conference": "NFC", "division": "East"},
    "PIT": {"name": "Pittsburgh Steelers", "conference": "AFC", "division": "North"},
    "SF": {"name": "San Francisco 49ers", "conference": "NFC", "division": "West"},
    "SEA": {"name": "Seattle Seahawks", "conference": "NFC", "division": "West"},
    "TB": {"name": "Tampa Bay Buccaneers", "conference": "NFC", "division": "South"},
    "TEN": {"name": "Tennessee Titans", "conference": "AFC", "division": "South"},
    "WAS": {"name": "Washington Commanders", "conference": "NFC", "division": "East"},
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
            completed INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS picks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id INTEGER NOT NULL REFERENCES games(id),
            picked_team TEXT NOT NULL REFERENCES teams(abbr),
            confidence INTEGER NOT NULL DEFAULT 1,
            UNIQUE(game_id)
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """)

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
        db.execute("INSERT INTO settings (key, value) VALUES ('current_season', '2025')")
        db.execute("INSERT INTO settings (key, value) VALUES ('current_week', '1')")

    db.commit()
    db.close()


def get_current_season_week(db: sqlite3.Connection) -> tuple[int, int]:
    season = int(db.execute("SELECT value FROM settings WHERE key = 'current_season'").fetchone()["value"])
    week = int(db.execute("SELECT value FROM settings WHERE key = 'current_week'").fetchone()["value"])
    return season, week


def get_team_ratings(db: sqlite3.Connection) -> list[dict]:
    rows = db.execute("SELECT * FROM teams ORDER BY elo DESC").fetchall()
    return [dict(r) for r in rows]


def get_week_games(db: sqlite3.Connection, season: int, week: int) -> list[dict]:
    rows = db.execute(
        "SELECT * FROM games WHERE season = ? AND week = ? ORDER BY id",
        (season, week),
    ).fetchall()
    games = []
    for row in rows:
        g = dict(row)
        home_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (g["home_team"],)).fetchone()["elo"]
        away_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (g["away_team"],)).fetchone()["elo"]
        g["home_elo"] = round(home_elo)
        g["away_elo"] = round(away_elo)
        g["home_prob"] = round(win_probability(home_elo, away_elo) * 100, 1)
        g["away_prob"] = round((1 - win_probability(home_elo, away_elo)) * 100, 1)
        g["spread"] = round(elo_spread(home_elo, away_elo), 1)
        g["elo_pick"] = g["home_team"] if g["home_prob"] > 50 else g["away_team"]

        # Get user pick
        pick = db.execute("SELECT picked_team FROM picks WHERE game_id = ?", (g["id"],)).fetchone()
        g["user_pick"] = pick["picked_team"] if pick else None

        g["home_name"] = NFL_TEAMS[g["home_team"]]["name"]
        g["away_name"] = NFL_TEAMS[g["away_team"]]["name"]
        games.append(g)
    return games


def make_pick(db: sqlite3.Connection, game_id: int, team: str) -> None:
    # Verify game exists and isn't completed
    game = db.execute("SELECT * FROM games WHERE id = ? AND completed = 0", (game_id,)).fetchone()
    if not game:
        raise ValueError("Game not found or already completed")
    if team not in (game["home_team"], game["away_team"]):
        raise ValueError("Invalid team for this game")

    db.execute(
        "INSERT OR REPLACE INTO picks (game_id, picked_team) VALUES (?, ?)",
        (game_id, team),
    )
    db.commit()


def enter_score(db: sqlite3.Connection, game_id: int, home_score: int, away_score: int) -> None:
    game = db.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    if not game:
        raise ValueError("Game not found")

    db.execute(
        "UPDATE games SET home_score = ?, away_score = ?, completed = 1 WHERE id = ?",
        (home_score, away_score, game_id),
    )

    # Update Elo ratings
    home_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (game["home_team"],)).fetchone()["elo"]
    away_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (game["away_team"],)).fetchone()["elo"]
    new_home, new_away = update_ratings(home_elo, away_elo, home_score, away_score)

    db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_home, game["home_team"]))
    db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_away, game["away_team"]))
    db.commit()


def get_scoreboard(db: sqlite3.Connection, season: int) -> dict:
    """Get user vs Elo model accuracy for the season."""
    games = db.execute(
        "SELECT g.*, p.picked_team FROM games g LEFT JOIN picks p ON g.id = p.game_id "
        "WHERE g.season = ? AND g.completed = 1",
        (season,),
    ).fetchall()

    user_correct = 0
    elo_correct = 0
    total = 0

    for g in games:
        if g["home_score"] is None:
            continue
        total += 1
        winner = g["home_team"] if g["home_score"] > g["away_score"] else g["away_team"]

        # Elo pick (we need to reconstruct, but for simplicity use home_prob > 50)
        # This is approximate - in production you'd store the pre-game Elo pick
        home_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (g["home_team"],)).fetchone()["elo"]
        away_elo = db.execute("SELECT elo FROM teams WHERE abbr = ?", (g["away_team"],)).fetchone()["elo"]
        elo_pick = g["home_team"] if win_probability(home_elo, away_elo) > 0.5 else g["away_team"]

        if elo_pick == winner:
            elo_correct += 1
        if g["picked_team"] == winner:
            user_correct += 1

    return {
        "total_games": total,
        "user_correct": user_correct,
        "elo_correct": elo_correct,
        "user_pct": round(user_correct / total * 100, 1) if total > 0 else 0,
        "elo_pct": round(elo_correct / total * 100, 1) if total > 0 else 0,
    }


def advance_week(db: sqlite3.Connection) -> None:
    season, week = get_current_season_week(db)
    # Check all games in current week are completed
    incomplete = db.execute(
        "SELECT COUNT(*) FROM games WHERE season = ? AND week = ? AND completed = 0",
        (season, week),
    ).fetchone()[0]
    if incomplete > 0:
        raise ValueError(f"Cannot advance: {incomplete} games still incomplete in week {week}")

    if week >= 18:
        # New season
        db.execute("UPDATE settings SET value = ? WHERE key = 'current_season'", (str(season + 1),))
        db.execute("UPDATE settings SET value = '1' WHERE key = 'current_week'")
        # Regress Elo ratings
        for team in db.execute("SELECT abbr, elo FROM teams").fetchall():
            new_elo = regress_to_mean(team["elo"])
            db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (new_elo, team["abbr"]))
    else:
        db.execute("UPDATE settings SET value = ? WHERE key = 'current_week'", (str(week + 1),))

    db.commit()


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
