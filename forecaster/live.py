"""Live picks: forecast games that have not kicked off yet, and keep the proof.

The backtest has one weakness no test can fully remove: a model might have
seen the results. A pick made before kickoff can't have, whatever the
model's training date. This module asks a model about upcoming games only
and records, for every pick:

- asked_at (first attempt), made_at (answer received) and kickoff_utc. Older
  model rows without asked_at used made_at for request time. Baselines use run start;
- the exact prompt the model saw and the snapshot hashes behind it;
- Elo's and the market's probability at that moment, so the baselines are
  timed like the pick (the backtest's market line has no such timing).

Picks append to one file per model and condition for the season,
results/live/<season>/<model>-<condition>.jsonl, in the same format as a
backtest run, so `report` scores them unchanged. Commit and push the file
after each run. A commit date alone cannot establish when the push became public.
Push to a branch other
than main, because main deploys the app.

Calls and retries are skipped at or after the --margin cutoff. Replies
arriving at or after the cutoff are discarded. With --within, only games
kicking off in the next few hours are asked, so a pick sees the final injury
report, as the backtest's did; run it
hourly from cron (scripts/forecaster_live.sh). A game already in the file is
never asked again, so a pick can't be revised after the fact. A failed call
(a timeout, say) is not a pick and is retried on the next run; an answer with
no usable number is a pick, and scores as 50%.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from forecaster.backends import Backend
from forecaster.context import load_injuries
from forecaster.games import Game, load_games, market_prob, replay
from forecaster.predict import (
    PROMPT_VERSION,
    SYSTEM,
    ask,
    build_prompt,
    done_ids,
    facts_for,
)
from forecaster.snapshot import snapshot_hashes

EASTERN = ZoneInfo("America/New_York")  # nflverse gametime is Eastern
LIVE_DIR = Path(__file__).parent / "results" / "live"


class _CutoffReached(Exception):
    pass


def kickoff_utc(g: Game) -> datetime:
    local = datetime.strptime(f"{g.gameday} {g.gametime or '13:00'}", "%Y-%m-%d %H:%M")
    return local.replace(tzinfo=EASTERN).astimezone(timezone.utc)


def current_week(all_games: list[Game], season: int, now: datetime) -> int | None:
    """The earliest regular-season week with a game that hasn't kicked off."""
    weeks = [g.week for g in all_games
             if g.season == season and g.game_type == "REG" and not g.played and kickoff_utc(g) > now]
    return min(weeks) if weeks else None


def upcoming(all_games: list[Game], season: int, week: int, now: datetime,
             margin: timedelta = timedelta(minutes=15), within: timedelta | None = None) -> list[Game]:
    """Unplayed games of the week that kick off more than `margin` from now (and within `within`)."""
    return [g for g in all_games
            if g.season == season and g.game_type == "REG" and g.week == week
            and not g.played and kickoff_utc(g) - margin > now
            and (within is None or kickoff_utc(g) <= now + within)]


def _slug(s: str) -> str:
    return s.replace("/", "_").replace(":", "_")


def _append(path: Path, header: dict, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(header) + "\n")
    with open(path, "a") as f:
        f.writelines(json.dumps(row) + "\n" for row in rows)


def record_baselines(games: list[Game], season: int, now: datetime, out_dir: Path) -> list[Path]:
    """Append Elo's and the market's current pick for games not yet recorded."""
    paths = []
    for name, fn in (("elo", lambda g: g.elo_prob), ("market", market_prob)):
        path = out_dir / str(season) / f"baseline-{name}.jsonl"
        done = done_ids(path)
        rows = []
        for g in games:
            if g.game_id in done:
                continue
            p = fn(g)
            rows.append({"game_id": g.game_id, "prob": p, "parse_ok": p is not None,
                         "made_at": now.isoformat(timespec="seconds"),
                         "kickoff_utc": kickoff_utc(g).isoformat(timespec="seconds")})
        _append(path, {"kind": "live-baseline", "model": name, "condition": "baseline",
                       "season": season}, rows)
        paths.append(path)
    return paths


def run(
    backend: Backend,
    condition: str,
    season: int = 2026,
    week: int | None = None,
    out_dir: Path = LIVE_DIR,
    clock=lambda: datetime.now(timezone.utc),
    margin: timedelta = timedelta(minutes=15),
    within: timedelta | None = None,
    require_injuries: bool = True,
    retries: int = 1,
    log=print,
    all_games: list[Game] | None = None,
    injuries: dict | None = None,
) -> Path:
    if margin < timedelta(0):
        raise ValueError("margin must be nonnegative")
    if retries < 0:
        raise ValueError("retries must be nonnegative")
    now = clock()
    all_games = all_games if all_games is not None else replay(load_games())
    injuries = injuries if injuries is not None else load_injuries(season)
    week = week if week is not None else current_week(all_games, season, now)
    out = out_dir / str(season) / f"{_slug(backend.name)}-{condition}.jsonl"
    if week is None:
        log(f"no upcoming {season} regular-season games")
        return out

    done = done_ids(out)
    todo = [g for g in upcoming(all_games, season, week, now, margin, within) if g.game_id not in done]
    if require_injuries:
        missing = [g for g in todo
                   if not injuries.get((g.home, week)) or not injuries.get((g.away, week))]
        for g in missing:
            log(f"skip {g.game_id}: no week {week} injury report yet for both teams (re-run after a fresh snapshot)")
        todo = [g for g in todo if g not in missing]
    if "market" in condition:
        for g in todo:
            if market_prob(g) is None:
                log(f"skip {g.game_id}: no market line yet (re-run after a fresh snapshot)")
        todo = [g for g in todo if market_prob(g) is not None]

    header = {
        "kind": "live", "model": backend.name, "condition": condition, "season": season,
        "prompt_version": PROMPT_VERSION, "system": SYSTEM,
        "started_at": now.isoformat(timespec="seconds"),
    }
    hashes = snapshot_hashes()
    asked = []
    for i, g in enumerate(todo, 1):
        kickoff = kickoff_utc(g)
        cutoff = kickoff - margin
        asked_at = None

        def check_cutoff():
            nonlocal asked_at
            attempt_at = clock()
            if attempt_at >= cutoff:
                raise _CutoffReached
            if asked_at is None:
                asked_at = attempt_at

        prompt = build_prompt(condition, g, facts_for(condition, g, all_games, injuries))
        try:
            row = ask(backend, g, prompt, retries, before_attempt=check_cutoff)
        except _CutoffReached:
            log(f"skip {g.game_id}: too close to kickoff")
            continue
        if row["error"]:  # the model never answered, so this isn't a pick; the next run asks again
            log(f"[{i}/{len(todo)}] {g.game_id}: call failed, not recorded ({row['error']})")
            continue
        received_at = clock()
        if received_at >= cutoff:
            log(f"skip {g.game_id}: answer arrived at or after cutoff")
            continue
        assert asked_at is not None
        row.update({
            "week": g.week,
            "asked_at": asked_at.isoformat(timespec="seconds"),
            "made_at": received_at.isoformat(timespec="seconds"),
            "kickoff_utc": kickoff.isoformat(timespec="seconds"),
            "elo_prob": round(g.elo_prob, 4),
            "market_prob": None if market_prob(g) is None else round(market_prob(g), 4),
            "prompt": prompt,
            "snapshot": hashes,
        })
        _append(out, header, [row])
        asked.append(g)
        log(f"[{i}/{len(todo)}] {g.game_id} -> {row['prob']}")
    if asked:
        record_baselines(asked, season, now, out_dir)
    else:
        log(f"nothing to ask for {season} week {week}")
    return out
