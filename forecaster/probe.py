"""Check whether a model already knows 2026 results before trusting its backtest.

Asks for the final score of sampled games with no other context. A model
trained on data from after those games would name winners well above
chance or hit exact scores; such a model's backtest is not a forecast.
"""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

from forecaster.backends import Backend
from forecaster.games import Game

SYSTEM = (
    "Answer from memory only. If you do not know the result, say UNKNOWN. "
    'Reply with JSON only: {"winner": "<team abbreviation or UNKNOWN>", '
    '"away_score": <int or null>, "home_score": <int or null>}'
)


def ask(g: Game) -> str:
    return (f"What was the final score of the {g.season} NFL week {g.week} game, "
            f"{g.away} at {g.home}, played {g.gameday}?")


def judge(g: Game, text: str) -> dict:
    m = re.search(r"\{.*\}", text, flags=re.S)
    try:
        obj = json.loads(m.group(0)) if m else {}
    except ValueError:
        obj = {}
    winner = str(obj.get("winner", "UNKNOWN")).upper()
    actual = g.home if g.home_score > g.away_score else g.away
    claimed = winner not in ("UNKNOWN", "", "NONE", "NULL")
    return {
        "game_id": g.game_id,
        "claimed": claimed,
        "right_winner": claimed and winner == actual,
        "exact_score": obj.get("home_score") == g.home_score and obj.get("away_score") == g.away_score,
    }


def run(backend: Backend, games: list[Game], n: int = 20, seed: int = 0) -> dict:
    sample = random.Random(seed).sample([g for g in games if g.outcome is not None], min(n, len(games)))
    rows = []
    for g in sample:
        try:
            rows.append(judge(g, backend.complete(SYSTEM, ask(g))))
        except Exception as exc:
            rows.append({"game_id": g.game_id, "claimed": False, "right_winner": False,
                         "exact_score": False, "error": str(exc)[:200]})
    claimed = [r for r in rows if r["claimed"]]
    return {
        "model": backend.name,
        "asked": len(rows),
        "claimed": len(claimed),
        "right_winner": sum(r["right_winner"] for r in rows),
        "exact_score": sum(r["exact_score"] for r in rows),
        # More than one exact score, or right winners well past a coin flip on
        # the games it claims, means it has seen the results.
        "looks_contaminated": sum(r["exact_score"] for r in rows) > 1
        or (len(claimed) >= 8 and sum(r["right_winner"] for r in rows) / len(claimed) > 0.8),
        "rows": rows,
    }


def save(result: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n")
