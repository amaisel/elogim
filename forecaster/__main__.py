"""Command line for the offline forecaster study. See --help for subcommands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from forecaster import backends, predict, probe, score
from forecaster.context import load_injuries
from forecaster.games import replay, load_games

RESULTS = Path(__file__).parent / "results"
SEASON = 2026  # the original backtest; its files stay at the top of results/


def _games(weeks: str, season: int = SEASON) -> list:
    lo, _, hi = weeks.partition("-")
    lo, hi = int(lo), int(hi or lo)
    return [g for g in replay(load_games())
            if g.season == season and g.game_type == "REG" and lo <= g.week <= hi and g.played]


def _results(season: int) -> Path:
    """Where a season's backtest files go: results/ for 2026, results/season-<year>/ otherwise."""
    return RESULTS if season == SEASON else RESULTS / f"season-{season}"


def _slug(s: str) -> str:
    return s.replace("/", "_").replace(":", "_")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m forecaster")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sn = sub.add_parser("snapshot", help="re-download and freeze the nflverse inputs")
    sn.add_argument("--seasons", default="2024,2025,2026", help="injury reports to fetch, comma-separated")

    b = sub.add_parser("baselines", help="write Elo and market picks")
    b.add_argument("--weeks", default="1-13")
    b.add_argument("--season", type=int, default=SEASON)

    for name in ("run", "probe"):
        p = sub.add_parser(name)
        p.add_argument("--backend", required=True, choices=["llm", "mlx", "openai", "fake"])
        p.add_argument("--model", required=True)
        p.add_argument("--base-url")
        p.add_argument("--reasoning-effort")
        p.add_argument("--weeks", default="1-13")
        p.add_argument("--season", type=int, default=SEASON)
        p.add_argument("--out")
        if name == "run":
            p.add_argument("--condition", choices=list(predict.CONDITIONS), default="alone")
            p.add_argument("--limit", type=int)
            p.add_argument("--repeats", type=int, default=1,
                           help="ask every game this many times, one file per pass (-r1, -r2, ...)")
        else:
            p.add_argument("-n", type=int, default=20)

    r = sub.add_parser("report", help="score saved runs")
    r.add_argument("paths", nargs="+")
    r.add_argument("--weeks", default="1-13")
    r.add_argument("--season", type=int, default=SEASON)
    r.add_argument("--against", help="baseline to compare with (default: that season's Elo baseline)")
    r.add_argument("--misses", type=int, default=0)
    r.add_argument("--json", action="store_true")

    frozen = sub.add_parser("frozen-report", help="reproduce the pooled comparisons from saved forecasts")
    frozen.add_argument("--games-source", type=Path, help="local copy of the pinned nflverse games CSV")

    st = sub.add_parser("stability", help="score repeated runs of one model and condition")
    st.add_argument("paths", nargs="+")
    st.add_argument("--weeks", default="1-13")
    st.add_argument("--season", type=int, default=SEASON)
    st.add_argument("--against", help="baseline to compare with (default: that season's Elo baseline)")
    st.add_argument("--json", action="store_true")

    lv = sub.add_parser("live", help="pick upcoming games before kickoff (see forecaster/live.py)")
    lv.add_argument("--backend", required=True, choices=["llm", "mlx", "openai", "fake"])
    lv.add_argument("--model", required=True)
    lv.add_argument("--base-url")
    lv.add_argument("--reasoning-effort")
    lv.add_argument("--condition", choices=list(predict.CONDITIONS), default="with_elo")
    lv.add_argument("--season", type=int, default=SEASON)
    lv.add_argument("--week", type=int, help="default: the next week with a game still to kick off")
    lv.add_argument("--margin", type=int, default=15, help="minutes before kickoff to stop asking")
    lv.add_argument("--within", type=float, help="only games kicking off in the next N hours")
    lv.add_argument("--refresh", action="store_true", help="re-freeze the snapshot first")
    lv.add_argument("--allow-missing-injuries", action="store_true")

    a = ap.parse_args(argv)
    if a.cmd == "run" and a.repeats < 1:
        ap.error("--repeats must be at least 1")
    if getattr(a, "against", "unset") is None:
        a.against = str(_results(a.season) / "baseline-elo.jsonl")

    if a.cmd == "snapshot":
        from forecaster.snapshot import freeze
        print(freeze(tuple(int(s) for s in a.seasons.split(","))))
        return 0

    if a.cmd == "frozen-report":
        from forecaster import frozen_report

        try:
            report = frozen_report.run(RESULTS, a.games_source)
        except (OSError, ValueError) as exc:
            ap.error(f"frozen-report: {exc}")
        print(json.dumps(report, indent=2))
        return 0

    if a.cmd == "baselines":
        for path in predict.baselines(_results(a.season), _games(a.weeks, a.season)):
            print(path)
        return 0

    if a.cmd == "live":
        from datetime import timedelta

        from forecaster import live
        if a.refresh:
            from forecaster.snapshot import freeze
            print(freeze())
        be = backends.make(a.backend, a.model, base_url=a.base_url, reasoning_effort=a.reasoning_effort)
        print(live.run(be, a.condition, season=a.season, week=a.week,
                       margin=timedelta(minutes=a.margin),
                       within=None if a.within is None else timedelta(hours=a.within),
                       require_injuries=not a.allow_missing_injuries))
        return 0

    if a.cmd in ("run", "probe"):
        be = backends.make(a.backend, a.model, base_url=a.base_url, reasoning_effort=a.reasoning_effort)
        if a.cmd == "run":
            out = Path(a.out) if a.out else _results(a.season) / f"{_slug(be.name)}-{a.condition}.jsonl"
            games = _games(a.weeks, a.season)
            injuries = load_injuries(a.season)
            for path in predict.repeat_paths(out, a.repeats):
                predict.run(be, a.condition, path, games=games, limit=a.limit, injuries=injuries)
                print(path)
        else:
            out = Path(a.out) if a.out else _results(a.season) / f"probe-{_slug(be.name)}.json"
            result = probe.run(be, _games(a.weeks, a.season), n=a.n)
            probe.save(result, out)
            print({k: v for k, v in result.items() if k != "rows"})
        return 0

    if a.cmd == "stability":
        return _stability(a)

    games = _games(a.weeks, a.season)
    against_meta, against = score.load_run(Path(a.against)) if Path(a.against).exists() else ({}, None)
    if against_meta.get("kind") == "live-baseline":
        # A game that kicked off before live picks began was never asked, so it isn't a blank pick.
        finished = len(games)
        games = [g for g in games if g.game_id in against]
        if len(games) < finished:
            print(f"left out {finished - len(games)} finished game(s) with no live pick", file=sys.stderr)
        if not any(g.outcome is not None for g in games):
            print("report: no live pick has a result yet", file=sys.stderr)
            return 1
    report = []
    for path in a.paths:
        meta, picks = score.load_run(Path(path))
        entry = {"model": meta["model"], "condition": meta["condition"], **score.metrics(picks, games)}
        if against is not None and Path(path).resolve() != Path(a.against).resolve():
            entry["vs_elo"] = score.bootstrap_vs(picks, against, games)
            entry["vs_elo_week"] = score.bootstrap_vs(picks, against, games, unit="week")
        entry["calibration"] = score.calibration(picks, games)
        if a.misses:
            entry["misses"] = score.misses(picks, games, a.misses)
        report.append(entry)

    if a.json:
        print(json.dumps(report, indent=2))
        return 0

    print(f"{'model':<34}{'cond':<10}{'games':>6}{'538 pts':>9}{'brier':>8}{'logloss':>9}{'acc/all':>8}  vs Elo (game 95% CI)")
    for e in sorted(report, key=lambda e: -e["points_538"]):
        vs = e.get("vs_elo")
        vs_s = f"{vs['diff']:+.1f} ({vs['ci95'][0]:+.1f}, {vs['ci95'][1]:+.1f})" if vs else ""
        print(f"{e['model']:<34}{e['condition']:<10}{e['games']:>6}{e['points_538']:>9.1f}"
              f"{e['brier']:>8.4f}{e['log_loss']:>9.4f}{e['accuracy']:>8.1%}  {vs_s}"
              + (f"  [{e['unusable']} unusable]" if e["unusable"] else ""))
    for e in report:
        print(f"\nCalibration, {e['model']} {e['condition']} (favourite's chance said vs won):")
        decided = e["accuracy_when_decided"]
        conditional = f"{decided:.1%}" if decided is not None else "n/a"
        print(f"  directional picks: {e['decided_games']}/{e['games']} ({e['decided_coverage']:.1%}); "
              f"accuracy among these {conditional}; {e['neutral_picks']} neutral, {e['unusable']} unusable")
        week = e.get("vs_elo_week")
        if week:
            print(f"  vs Elo, week sensitivity ({week['resampling_units']} season-weeks):"
                  f" {week['diff']:+.1f} ({week['ci95'][0]:+.1f}, {week['ci95'][1]:+.1f})")
        for c in e["calibration"]:
            if c["n"]:
                print(f"  {c['range']:<9} n={c['n']:<4} said {c['said']:.0%}  won {c['won']:.0%}")
        for m in e.get("misses", []):
            print(f"  miss {m['points']:+.1f}: {m['score']} (said {m['prob']:.0%} home) {m['reason']}")
    return 0


def _stability(a: argparse.Namespace) -> int:
    missing = [p for p in [*a.paths, a.against] if not Path(p).exists()]
    if missing:
        print(f"stability: no such file: {', '.join(missing)}", file=sys.stderr)
        return 2
    games = _games(a.weeks, a.season)
    runs = [score.load_run(Path(p)) for p in a.paths]
    labels = {(meta["model"], meta["condition"]) for meta, _ in runs}
    if len(labels) != 1:
        print(f"stability compares repeats of one model and condition, got {sorted(labels)}", file=sys.stderr)
        return 2
    model, condition = labels.pop()
    result = score.stability([picks for _, picks in runs], score.load_run(Path(a.against))[1], games)
    if a.json:
        print(json.dumps({"model": model, "condition": condition, **result}, indent=2))
        return 0
    print(f"{model} {condition}: {len(runs)} runs")
    for path, m in zip(a.paths, result["runs"]):
        extra = f"  [{m['unusable']} unusable]" if m["unusable"] else ""
        print(f"  {Path(path).name:<44}{m['points_538']:>8.1f} pts  brier {m['brier']:.4f}{extra}")
    lo, hi = result["points_range"]
    print(f"  per run: mean {result['points_mean']:.1f}, sd {result['points_sd']:.1f}, range {lo:.1f} to {hi:.1f}")
    av, vs = result["averaged"], result["averaged_vs"]
    print(f"  averaged probability: {av['points_538']:.1f} pts  brier {av['brier']:.4f}  log loss {av['log_loss']:.4f}"
          f"  vs Elo {vs['diff']:+.1f} ({vs['ci95'][0]:+.1f}, {vs['ci95'][1]:+.1f}),"
          f" ahead in {vs['share_better']:.0%} of resamples")
    week = result["averaged_vs_week"]
    print(f"  week sensitivity ({week['resampling_units']} season-weeks): "
          f"{week['diff']:+.1f} ({week['ci95'][0]:+.1f}, {week['ci95'][1]:+.1f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
