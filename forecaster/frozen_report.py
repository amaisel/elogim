"""Reproduce the pooled 750-game comparisons from the saved forecasts."""

from __future__ import annotations

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from forecaster import score, snapshot
from forecaster.games import load_games

GAMES_URL = (
    "https://raw.githubusercontent.com/nflverse/nfldata/"
    "cba7ef9fc30e80cfaf9d7cce5539910db63506c5/data/games.csv"
)
# The published snapshot's hash stays fixed when `snapshot` refreshes MANIFEST.json.
GAMES_SHA256 = "f6b38351f93dbbbabac030f55ea81a12c96299a83598d8e34b9d8db172d88d0f"
LAST_WEEKS = {2024: 18, 2025: 18, 2026: 14}
MODEL = "llm_gpt-oss-120b"


def _load_complete(path: Path, game_ids: set[str]) -> dict[str, dict]:
    _, picks = score.load_run(path)
    missing = sorted(game_ids - picks.keys())
    if missing:
        raise ValueError(f"{path}: missing {len(missing)} game(s), starting with {missing[0]}")
    for game_id in sorted(game_ids):
        if "prob" not in picks[game_id]:
            raise ValueError(f"{path}: game {game_id} has no probability field")
    return {game_id: picks[game_id] for game_id in game_ids}


def run(results_dir: Path, games_source: Path | None = None) -> dict:
    csv_text = snapshot.fetch_csv(GAMES_URL) if games_source is None else games_source.read_text()
    with TemporaryDirectory() as temp_dir:
        path = Path(temp_dir) / "games.csv"
        snapshot.write_games(path, csv_text, first_season=2021, last_season=2026)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != GAMES_SHA256:
            raise ValueError(f"games.csv SHA-256 {digest} does not match the frozen hash {GAMES_SHA256}")
        games = [g for g in load_games(path) if g.game_type == "REG" and g.played
                 and 1 <= g.week <= LAST_WEEKS.get(g.season, 0)]

    def pooled(name: str, root: Path = results_dir) -> dict[str, dict]:
        picks = {}
        for season in LAST_WEEKS:
            season_dir = root if season == 2026 else root / f"season-{season}"
            game_ids = {g.game_id for g in games if g.season == season}
            picks.update(_load_complete(season_dir / f"{name}.jsonl", game_ids))
        return picks

    frozen_baselines = results_dir / "frozen-baselines"
    elo = pooled("baseline-elo", frozen_baselines)
    with_elo = pooled(f"{MODEL}-with_elo")
    repeat_ids = {g.game_id for g in games if g.season == 2026 and g.week <= 13}
    repeats = [_load_complete(results_dir / f"{MODEL}-with_elo-r{i}.jsonl", repeat_ids) for i in range(1, 6)]
    five_pass = with_elo | score.average_runs(repeats)
    comparisons = {
        "market": pooled("baseline-market", frozen_baselines),
        "alone": pooled(f"{MODEL}-alone"),
        "with_elo": with_elo,
        "with_elo_five_pass_2026_weeks_1_13": five_pass,
    }
    return {
        "games_sha256": digest,
        "elo": score.metrics(elo, games),
        "comparisons": {
            name: {**score.metrics(picks, games), "vs_elo": score.bootstrap_vs(picks, elo, games),
                   "vs_elo_week": score.bootstrap_vs(picks, elo, games, unit="week")}
            for name, picks in comparisons.items()
        },
    }
