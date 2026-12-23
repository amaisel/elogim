"""Score saved picks against results.

Every pick is scored with the league's own 538 Brier points, plus the plain
Brier score, log loss, accuracy and a calibration table. A model that fails
to give a usable number on a game is scored as 50%, which is what a blank
slider is worth in N4L, so a model can't look better by skipping hard games.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path

from elogim.data import brier_points

from forecaster.games import Game


def load_run(path: Path) -> tuple[dict, dict[str, dict]]:
    lines = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return lines[0], {row["game_id"]: row for row in lines[1:]}


def _probs(picks: dict[str, dict], games: list[Game]) -> list[tuple[float, float]]:
    pairs = []
    for g in games:
        if g.outcome is None:
            continue
        row = picks.get(g.game_id)
        p = row["prob"] if row and row.get("prob") is not None else 0.5
        pairs.append((p, g.outcome))
    return pairs


def metrics(picks: dict[str, dict], games: list[Game]) -> dict:
    pairs = _probs(picks, games)
    n = len(pairs)
    scored = [g for g in games if g.outcome is not None]
    missing = sum(1 for g in scored if (picks.get(g.game_id) or {}).get("prob") is None)
    decided = [(p, o) for p, o in pairs if p != 0.5]
    correct = sum((p > 0.5) == (o == 1.0) for p, o in decided)
    eps = 1e-6
    return {
        "games": n,
        "unusable": missing,
        "points_538": round(sum(brier_points(p, o) for p, o in pairs), 1),
        "brier": round(sum((p - o) ** 2 for p, o in pairs) / n, 4),
        "log_loss": round(-sum(o * math.log(max(p, eps)) + (1 - o) * math.log(max(1 - p, eps))
                               for p, o in pairs) / n, 4),
        # Preserve the original denominator, where neutral/missing picks earn no win.
        "accuracy": round(correct / n, 3),
        "neutral_picks": n - len(decided) - missing,
        "decided_games": len(decided),
        "decided_coverage": round(len(decided) / n, 3),
        "accuracy_when_decided": round(correct / len(decided), 3) if decided else None,
    }


def calibration(picks: dict[str, dict], games: list[Game], bins: int = 5) -> list[dict]:
    """Bucket picks by the favourite's probability and compare with how often favourites won."""
    buckets: list[list[tuple[float, float]]] = [[] for _ in range(bins)]
    for p, o in _probs(picks, games):
        fav_p, fav_won = (p, o) if p >= 0.5 else (1 - p, 1 - o)
        i = min(int((fav_p - 0.5) / (0.5 / bins)), bins - 1)
        buckets[i].append((fav_p, fav_won))
    out = []
    for i, b in enumerate(buckets):
        lo = 0.5 + i * 0.5 / bins
        out.append({
            "range": f"{lo:.0%}-{lo + 0.5 / bins:.0%}",
            "n": len(b),
            "said": round(sum(p for p, _ in b) / len(b), 3) if b else None,
            "won": round(sum(o for _, o in b) / len(b), 3) if b else None,
        })
    return out


def bootstrap_vs(a: dict[str, dict], b: dict[str, dict], games: list[Game],
                 n: int = 2000, seed: int = 0, unit: str = "game") -> dict:
    """Paired 538-point difference, resampling games or whole season-week totals.

    The week sensitivity retains within-week dependence but not cross-week
    dependence. It draws as many weeks as observed, allowing game counts to vary.
    """
    if unit not in ("game", "week"):
        raise ValueError("unit must be game or week")
    pa, pb = _probs(a, games), _probs(b, games)
    diffs = [brier_points(x[0], x[1]) - brier_points(y[0], y[1]) for x, y in zip(pa, pb)]
    blocks = diffs
    if unit == "week":
        by_week: dict[tuple[int, int], float] = {}
        scored = (g for g in games if g.outcome is not None)
        for g, diff in zip(scored, diffs):
            key = (g.season, g.week)
            by_week[key] = by_week.get(key, 0.0) + diff
        blocks = [by_week[key] for key in sorted(by_week)]
    rng = random.Random(seed)
    totals = sorted(sum(rng.choice(blocks) for _ in blocks) for _ in range(n))
    return {
        "diff": round(sum(diffs), 1),
        "resampling_unit": unit,
        "resampling_units": len(blocks),
        "ci95": (round(totals[int(0.025 * n)], 1), round(totals[int(0.975 * n) - 1], 1)),
        "share_better": round(sum(t > 0 for t in totals) / n, 3),
    }


def average_runs(runs: list[dict[str, dict]]) -> dict[str, dict]:
    """One pick per game: the mean of the usable probabilities across repeated runs.

    A game with no usable reply in any run stays unusable, so it still scores
    as 50% like any other blank pick.
    """
    ids = {gid for picks in runs for gid in picks}
    out = {}
    for gid in ids:
        probs = [p["prob"] for picks in runs if (p := picks.get(gid)) and p.get("prob") is not None]
        out[gid] = {"prob": sum(probs) / len(probs) if probs else None, "n": len(probs)}
    return out


def stability(runs: list[dict[str, dict]], against: dict[str, dict], games: list[Game]) -> dict:
    """How much repeated runs of one model and condition move its score.

    Each run is scored on its own; then the runs' probabilities are averaged
    per game and that average is scored and compared with `against` (Elo)
    using the same paired bootstrap as the single-run report.
    """
    per_run = [metrics(picks, games) for picks in runs]
    points = [m["points_538"] for m in per_run]
    mean = sum(points) / len(points)
    sd = math.sqrt(sum((x - mean) ** 2 for x in points) / (len(points) - 1)) if len(points) > 1 else 0.0
    averaged = average_runs(runs)
    return {
        "runs": per_run,
        "points_mean": round(mean, 1),
        "points_sd": round(sd, 1),
        "points_range": (min(points), max(points)),
        "averaged": metrics(averaged, games),
        "averaged_vs": bootstrap_vs(averaged, against, games),
        "averaged_vs_week": bootstrap_vs(averaged, against, games, unit="week"),
    }


def misses(picks: dict[str, dict], games: list[Game], k: int = 5) -> list[dict]:
    """The k picks that cost the most points."""
    rows = []
    for g in games:
        row = picks.get(g.game_id)
        if g.outcome is None or not row or row.get("prob") is None:
            continue
        rows.append({
            "game_id": g.game_id, "prob": row["prob"],
            "points": round(brier_points(row["prob"], g.outcome), 1),
            "score": f"{g.away} {g.away_score} at {g.home} {g.home_score}",
            "reason": row.get("reason", ""),
        })
    return sorted(rows, key=lambda r: r["points"])[:k]
