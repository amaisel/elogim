"""Freeze the public inputs the backtest reads, so every run sees the same data.

The data files are downloaded on your machine and are not committed (see
NOTICE.md > nflverse). What is committed is data/MANIFEST.json: row counts
and SHA-256 hashes of each file, which every run records in its header, so a
result can be traced to the exact snapshot it used.

Two nflverse files are filtered to the columns the backtest uses and written
under forecaster/data/:

- games.csv: 2021 onward, for the Elo replay, the market line and outcomes.
  Columns that are only known after kickoff (weather readings, the actual
  starting quarterbacks, the referee) are dropped here so no later step can
  leak them into a prompt by accident.
- injuries_<season>.csv: the final weekly injury report (Out, Doubtful,
  Questionable), which teams publish before the game. One 2024 row was changed
  after kickoff (README.md > Keeping it honest); it is kept so the file still
  matches the hash in the saved runs. One file per season backtested (2024 to
  2026 by default).

Live picks (forecaster/live.py) re-freeze before each run, so the hashes a
live row records name the data it was made from.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime, timezone
from pathlib import Path

import requests

DATA_DIR = Path(__file__).parent / "data"
GAMES_URL = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"
INJURIES_URL = (
    "https://github.com/nflverse/nflverse-data/releases/download/injuries/injuries_{season}.csv"
)

GAME_COLUMNS = [
    "game_id", "season", "game_type", "week", "gameday", "weekday", "gametime",
    "away_team", "away_score", "home_team", "home_score", "location",
    "away_rest", "home_rest", "away_moneyline", "home_moneyline", "spread_line",
    "div_game", "roof",
]
INJURY_COLUMNS = [
    "season", "game_type", "team", "week", "position", "full_name",
    "report_primary_injury", "report_status",
]


def fetch_csv(url: str) -> str:
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    return resp.text


def _write(path: Path, rows: list[dict], columns: list[str]) -> None:
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


DEFAULT_SEASONS = (2024, 2025, 2026)


def write_games(path: Path, csv_text: str, first_season: int, last_season: int) -> int:
    """Filter the nflverse games CSV to the snapshot's seasons and columns."""
    games = [row for row in csv.DictReader(io.StringIO(csv_text))
             if first_season <= int(row["season"]) <= last_season]
    _write(path, games, GAME_COLUMNS)
    return len(games)


def freeze(seasons: tuple[int, ...] = DEFAULT_SEASONS, first_season: int = 2021) -> dict[str, int]:
    """Download and write the snapshot. Returns row counts per file."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    game_count = write_games(DATA_DIR / "games.csv", fetch_csv(GAMES_URL), first_season, max(seasons))
    sources, rows = {"games.csv": GAMES_URL}, {"games.csv": game_count}

    for season in sorted(seasons):
        url = INJURIES_URL.format(season=season)
        injuries = [row for row in csv.DictReader(io.StringIO(fetch_csv(url))) if row.get("report_status")]
        name = f"injuries_{season}.csv"
        _write(DATA_DIR / name, injuries, INJURY_COLUMNS)
        sources[name], rows[name] = url, len(injuries)

    manifest = {
        "retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sources": sources,
        "rows": rows,
        "sha256": snapshot_hashes(),
    }
    (DATA_DIR / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest["rows"]


def snapshot_hashes() -> dict[str, str]:
    """SHA-256 of each data file present, so a run can say which snapshot it saw."""
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(DATA_DIR.glob("*.csv"))
    }
