"""
One-time bootstrap: replay NFL history to compute current Elo ratings.

1. Replay 1920-2020 from the 538 CSV (og/data/nfl_games.csv)
2. Fetch 2021-2025 schedules from nflverse
3. Replay those seasons through our Elo engine
4. Apply between-season mean reversion into the upcoming season
5. Write final ratings into the teams table (SQLite or Postgres)
"""

import csv
import io
from pathlib import Path

import requests

from elogim.elo import (
    HOME_ADVANTAGE,
    INITIAL_ELO,
    K_FACTOR,
    margin_of_victory_multiplier,
    regress_to_mean,
    win_probability,
)

NFLVERSE_URL = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"
OG_CSV = Path(__file__).parent.parent / "og" / "data" / "nfl_games.csv"

# nflverse uses "LA" for the Rams; our app uses "LAR"
TEAM_MAP = {"LA": "LAR", "OAK": "LV", "SD": "LAC", "STL": "LAR"}

# Historical team abbrevs from the 538 CSV that map to modern franchises.
# Anything missing here is silently dropped by the `mapped in NFL_TEAMS`
# filter in replay_538_csv, and that franchise restarts at a flat 1500 --
# so this map must cover every abbreviation the CSV uses for a live team.
HIST_TEAM_MAP = {"OAK": "LV", "SD": "LAC", "STL": "LAR", "WSH": "WAS"}


def _map_team(abbr: str) -> str:
    return TEAM_MAP.get(abbr, abbr)


def replay_538_csv() -> dict[str, float]:
    """Replay all games in the 538 CSV and return end-of-2020 Elo ratings."""
    teams: dict[str, dict] = {}

    # Seed from initial_elos.csv
    initial_path = Path(__file__).parent.parent / "og" / "data" / "initial_elos.csv"
    with open(initial_path) as f:
        for row in csv.DictReader(f):
            teams[row["team"]] = {"elo": float(row["elo"]), "season": None}

    with open(OG_CSV) as f:
        for game in csv.DictReader(f):
            season = int(game["season"])
            t1, t2 = game["team1"], game["team2"]

            for t in (t1, t2):
                if t not in teams:
                    teams[t] = {"elo": INITIAL_ELO, "season": None}
                # Season reversion
                if teams[t]["season"] and season != teams[t]["season"]:
                    teams[t]["elo"] = regress_to_mean(teams[t]["elo"])
                teams[t]["season"] = season

            if game["score1"] == "" or game["score1"] is None:
                continue

            score1, score2 = int(game["score1"]), int(game["score2"])
            neutral = int(game["neutral"]) == 1

            elo1, elo2 = teams[t1]["elo"], teams[t2]["elo"]
            hfa = 0 if neutral else HOME_ADVANTAGE

            # Compute expected outcome (team1 is home unless neutral)
            prob1 = 1.0 / (1.0 + 10 ** (-(elo1 - elo2 + hfa) / 400))
            result1 = 1.0 if score1 > score2 else (0.0 if score1 < score2 else 0.5)

            elo_diff = abs(elo1 - elo2 + hfa)
            margin = abs(score1 - score2)
            mov = margin_of_victory_multiplier(elo_diff, margin)

            shift = K_FACTOR * mov * (result1 - prob1)
            teams[t1]["elo"] += shift
            teams[t2]["elo"] -= shift

    # Map historical abbreviations to modern ones and keep only active teams
    from elogim.data import NFL_TEAMS

    modern: dict[str, float] = {}
    for abbr, info in teams.items():
        mapped = HIST_TEAM_MAP.get(abbr, abbr)
        if mapped in NFL_TEAMS:
            modern[mapped] = info["elo"]

    return modern


def fetch_nflverse_games(start_season: int = 2021, end_season: int = 2025) -> list[dict]:
    """Fetch completed games from nflverse for the given season range."""
    resp = requests.get(NFLVERSE_URL, timeout=30)
    resp.raise_for_status()

    games = []
    reader = csv.DictReader(io.StringIO(resp.text))
    for row in reader:
        season = int(row["season"])
        if season < start_season or season > end_season:
            continue
        if row["home_score"] == "" or row["away_score"] == "":
            continue

        games.append(
            {
                "season": season,
                "game_type": row["game_type"],
                "week": int(row["week"]),
                "home_team": _map_team(row["home_team"]),
                "away_team": _map_team(row["away_team"]),
                "home_score": int(row["home_score"]),
                "away_score": int(row["away_score"]),
                "neutral": row.get("location", "") == "Neutral",
                "gameday": row.get("gameday", ""),
            }
        )

    games.sort(key=lambda g: (g["season"], g["week"], g["gameday"]))
    return games


def run_backfill() -> dict[str, float]:
    """
    Full backfill: replay 538 history then 2021-2025 nflverse data.
    Returns final Elo ratings dict.
    """
    print("Replaying 538 historical data (1920-2020)...")
    ratings = replay_538_csv()
    print(f"  Got ratings for {len(ratings)} modern teams")

    # Apply season reversion from 2020 -> 2021
    for team in ratings:
        ratings[team] = regress_to_mean(ratings[team])

    print("Fetching 2021-2025 game data from nflverse...")
    games = fetch_nflverse_games(2021, 2025)
    print(f"  Got {len(games)} games")

    current_season = 2021
    for game in games:
        # Apply season reversion at year boundaries
        if game["season"] != current_season:
            for team in ratings:
                ratings[team] = regress_to_mean(ratings[team])
            current_season = game["season"]
            print(f"  Season reversion applied for {current_season}")

        home, away = game["home_team"], game["away_team"]
        if home not in ratings:
            ratings[home] = INITIAL_ELO
        if away not in ratings:
            ratings[away] = INITIAL_ELO

        elo_h, elo_a = ratings[home], ratings[away]
        hfa = 0 if game["neutral"] else HOME_ADVANTAGE

        prob_h = 1.0 / (1.0 + 10 ** (-(elo_h - elo_a + hfa) / 400))
        result_h = (
            1.0
            if game["home_score"] > game["away_score"]
            else (0.0 if game["home_score"] < game["away_score"] else 0.5)
        )

        elo_diff = abs(elo_h - elo_a + hfa)
        margin = abs(game["home_score"] - game["away_score"])
        mov = margin_of_victory_multiplier(elo_diff, margin)

        shift = K_FACTOR * mov * (result_h - prob_h)
        ratings[home] += shift
        ratings[away] -= shift

    print("\nFinal 2025 end-of-season Elo ratings:")
    for team, elo in sorted(ratings.items(), key=lambda x: -x[1])[:10]:
        print(f"  {team}: {elo:.0f}")
    print("  ...")

    return ratings


def backfill_db() -> None:
    """Run backfill and write results into the database (SQLite or Postgres).

    The replayed ratings are end-of-last-season values. A bootstrapped DB
    starts directly in the new season, so advance_week's season-boundary
    reversion never fires for the rollover — apply it here instead.
    """
    from elogim.data import get_db, init_db

    init_db()
    ratings = run_backfill()

    for team in ratings:
        ratings[team] = regress_to_mean(ratings[team])

    print("\nAfter between-season reversion (ratings for the upcoming season):")
    for team, elo in sorted(ratings.items(), key=lambda x: -x[1])[:5]:
        print(f"  {team}: {elo:.0f}")

    db = get_db()
    for team, elo in ratings.items():
        db.execute("UPDATE teams SET elo = ? WHERE abbr = ?", (elo, team))
    db.commit()
    db.close()

    print(f"\nUpdated {len(ratings)} team Elo ratings in database.")


if __name__ == "__main__":
    backfill_db()
