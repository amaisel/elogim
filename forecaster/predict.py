"""Ask a model for each game's home win probability and save the picks.

Runs are JSON Lines: a header line with the run's settings, then one line
per game. A run that stops partway can be resumed with the same output
path; games already in the file are skipped.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from forecaster.backends import Backend
from forecaster.context import fact_sheet, load_injuries
from forecaster.games import Game, market_prob, replay, load_games
from forecaster.snapshot import snapshot_hashes

PROMPT_VERSION = 1
LOW, HIGH = 0.01, 0.99

SYSTEM = (
    "You forecast NFL games. Give the probability that the HOME team wins, as a "
    "number between 0 and 1, using only the facts given and what you knew before "
    "this season. Reply with JSON only, no other text: "
    '{"home_win_prob": <number>, "reason": "<one short sentence>"}'
)

_ASK = "Home team: {home}. Probability that {home} wins?"

# Each condition adds one thing to the same fact sheet, so comparing two of
# them measures what that thing is worth. `alone` and `with_elo` are the
# original backtest's prompts and must not change.
CONDITIONS = {
    "alone": "Facts:\n{facts}\n\n" + _ASK,
    "with_elo": (
        "Facts:\n{facts}\n\nAn Elo rating model gives {home} a {elo:.0%} chance to win. "
        "Adjust it only where the facts above justify it.\n\n" + _ASK
    ),
    "with_market": (
        "Facts:\n{facts}\n\nThe betting market gives {home} a {market:.0%} chance to win. "
        "Adjust it only where the facts above justify it.\n\n" + _ASK
    ),
    "with_elo_market": (
        "Facts:\n{facts}\n\nAn Elo rating model gives {home} a {elo:.0%} chance to win, and the "
        "betting market gives {home} a {market:.0%} chance. "
        "Start from these and adjust only where the facts above justify it.\n\n" + _ASK
    ),
    "stats": "Facts:\n{facts}\n\n" + _ASK,  # fact sheet plus scoring and recent results
    "stats_with_elo": (
        "Facts:\n{facts}\n\nAn Elo rating model gives {home} a {elo:.0%} chance to win. "
        "Adjust it only where the facts above justify it.\n\n" + _ASK
    ),
}
STATS_CONDITIONS = {"stats", "stats_with_elo"}


def facts_for(condition: str, g: Game, all_games: list[Game], injuries: dict) -> str:
    return fact_sheet(g, all_games, injuries, stats=condition in STATS_CONDITIONS)


def build_prompt(condition: str, g: Game, facts: str) -> str:
    template = CONDITIONS[condition]
    market = market_prob(g)
    if "{market" in template and market is None:
        raise ValueError(f"{g.game_id} has no market line for condition {condition}")
    return template.format(facts=facts, home=g.home, elo=g.elo_prob, market=market or 0.0)


# Read the whole value, not a numeric prefix of a malformed token.
_NUM = re.compile(r'(?<!\w)"?home_win_prob"?\s*[:=]\s*(?:"([^"\n]*)"|([^\s,}\]]+(?:[ \t]+%)?))')
_VALUE = re.compile(r'([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(%?)')


def _probability(value: object) -> float | None:
    """Normalize a number or percentage, without treating booleans as numbers."""
    if isinstance(value, bool):
        return None
    percent = False
    if isinstance(value, str):
        match = _VALUE.fullmatch(value.strip())
        if not match:
            return None
        value, unit = match.groups()
        percent = unit == "%"
    elif not isinstance(value, (int, float)):
        return None
    try:
        prob = float(value)
    except (ValueError, OverflowError):
        return None
    return _clamp(prob / 100 if percent or prob > 1 else prob)


def parse(text: str) -> tuple[float | None, str]:
    """Pull (probability, reason) out of a reply. Accepts 0.62, 62 or 62%."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    match = re.search(r"\{.*\}", text, flags=re.S)
    if match:
        try:
            obj = json.loads(match.group(0))
        except ValueError:
            pass
        else:
            if isinstance(obj, dict):
                # A valid JSON object with a bad probability is a failed reply;
                # do not extract a different number from its reason.
                reason = str(obj.get("reason", ""))[:300]
                return _probability(obj.get("home_win_prob")), reason
    m = _NUM.search(text)
    if m:
        return _probability(m.group(1) if m.group(1) is not None else m.group(2)), ""
    return None, ""


def _clamp(p: float) -> float | None:
    if p != p or p < 0 or p > 1:  # NaN or out of range
        return None
    return min(max(p, LOW), HIGH)


def done_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {json.loads(line)["game_id"] for line in path.read_text().splitlines()[1:] if line.strip()}


def run(
    backend: Backend,
    condition: str,
    out: Path,
    games: list[Game] | None = None,
    limit: int | None = None,
    retries: int = 1,
    log=print,
    all_games: list[Game] | None = None,
    injuries: dict | None = None,
) -> Path:
    all_games = all_games if all_games is not None else replay(load_games())
    injuries = injuries if injuries is not None else load_injuries()
    if games is None:
        games = [g for g in all_games if g.season == 2026 and g.game_type == "REG" and 1 <= g.week <= 13 and g.played]
    if limit:
        games = games[:limit]

    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        header = {
            "kind": "run", "model": backend.name, "condition": condition,
            "prompt_version": PROMPT_VERSION, "system": SYSTEM,
            "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "snapshot": snapshot_hashes(),
        }
        out.write_text(json.dumps(header) + "\n")
    done = done_ids(out)

    with open(out, "a") as f:
        for i, g in enumerate(games, 1):
            if g.game_id in done:
                continue
            prompt = build_prompt(condition, g, facts_for(condition, g, all_games, injuries))
            row = ask(backend, g, prompt, retries)
            f.write(json.dumps(row) + "\n")
            f.flush()
            log(f"[{i}/{len(games)}] {g.game_id} -> {row['prob']}")
    return out


def ask(backend: Backend, g: Game, prompt: str, retries: int = 1, *,
        before_attempt: Callable[[], None] | None = None) -> dict:
    """Ask for one game's pick, retrying an unusable reply or recording backend failures.

    The caller can stop the loop by raising from the guard before an attempt.
    """
    prob, reason, raw, error = None, "", "", ""
    start = time.monotonic()
    for _ in range(retries + 1):
        if before_attempt is not None:
            before_attempt()
        try:
            raw = backend.complete(SYSTEM, prompt)
            prob, reason = parse(raw)
            error = ""
            if prob is not None:
                break
        except Exception as exc:  # keep going; the failure is recorded
            error = str(exc)[:300]
    return {
        "game_id": g.game_id, "prob": prob, "reason": reason,
        "parse_ok": prob is not None, "error": error,
        "latency_s": round(time.monotonic() - start, 2), "raw": raw[:1000],
    }


def repeat_paths(out: Path, repeats: int) -> list[Path]:
    """The file for each pass: `out` itself for one pass, else out-r1.jsonl, out-r2.jsonl, ..."""
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    if repeats == 1:
        return [out]
    return [out.with_name(f"{out.stem}-r{i}{out.suffix}") for i in range(1, repeats + 1)]


def baselines(out_dir: Path, games: list[Game] | None = None) -> list[Path]:
    """Write the Elo and market picks in the same format as a model run."""
    if games is None:
        games = [g for g in replay(load_games())
                 if g.season == 2026 and g.game_type == "REG" and 1 <= g.week <= 13 and g.played]
    paths = []
    for name, fn in (("elo", lambda g: g.elo_prob), ("market", market_prob)):
        path = out_dir / f"baseline-{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps({"kind": "baseline", "model": name, "condition": "baseline"})]
        for g in games:
            p = fn(g)
            lines.append(json.dumps({"game_id": g.game_id, "prob": p, "parse_ok": p is not None}))
        path.write_text("\n".join(lines) + "\n")
        paths.append(path)
    return paths
