"""Build each game's fact sheet from pre-game information.

What goes in: both teams, home or neutral site, rest days, division game,
roof, each team's record from earlier weeks only, and the final injury
report for that week (players listed Out, Doubtful or Questionable).

The `stats` conditions add each team's scoring so far (points for and
against per game, from earlier weeks only) and its last three results.

What stays out: the score, the betting line, weather readings and the
actual starting quarterbacks (those are recorded after the game; the
snapshot drops them). Records count only weeks before this game's week, so
a Thursday result never reaches a Sunday prompt.

Two inputs aren't from before game day (see README.md): one 2024 injury row
was changed after kickoff, and open/closed at a retractable roof is filled in
later. Both stay, so the saved runs' prompts can be rebuilt.
"""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

from elogim.data import NFL_TEAMS

from forecaster.games import DATA_DIR, Game, team

STATUS_ORDER = {"Out": 0, "Doubtful": 1, "Questionable": 2}
# Positions listed first in a team's report, since they move a game most.
POSITION_ORDER = {p: i for i, p in enumerate(
    ["QB", "RB", "WR", "TE", "T", "G", "C", "DE", "DT", "LB", "CB", "S", "K", "P"]
)}
MAX_INJURIES_PER_TEAM = 12


def load_injuries(season: int = 2026, path: Path | None = None) -> dict[tuple[str, int], list[dict]]:
    """(team, week) -> report rows, most serious and most important positions first."""
    path = path or DATA_DIR / f"injuries_{season}.csv"
    out: dict[tuple[str, int], list[dict]] = defaultdict(list)
    with open(path) as f:
        for r in csv.DictReader(f):
            if r["report_status"] in STATUS_ORDER and r["game_type"] == "REG":
                out[(team(r["team"]), int(r["week"]))].append(r)
    for rows in out.values():
        rows.sort(key=lambda r: (STATUS_ORDER[r["report_status"]],
                                 POSITION_ORDER.get(r["position"], 99), r["full_name"]))
    return out


def records_before(games: list[Game], season: int, week: int) -> dict[str, tuple[int, int, int]]:
    """Win-loss-tie for each team from regular-season games in earlier weeks."""
    rec: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    for g in games:
        if g.season != season or g.game_type != "REG" or g.week >= week or not g.played:
            continue
        if g.home_score == g.away_score:
            rec[g.home][2] += 1
            rec[g.away][2] += 1
        elif g.home_score > g.away_score:
            rec[g.home][0] += 1
            rec[g.away][1] += 1
        else:
            rec[g.away][0] += 1
            rec[g.home][1] += 1
    return {t: tuple(v) for t, v in rec.items()}


def form_before(games: list[Game], season: int, week: int) -> dict[str, dict]:
    """Points for/against and results, oldest first, from regular-season games in earlier weeks."""
    form: dict[str, dict] = defaultdict(lambda: {"pf": 0, "pa": 0, "results": []})
    for g in sorted(games, key=lambda g: (g.week, g.gameday, g.gametime)):
        if g.season != season or g.game_type != "REG" or g.week >= week or not g.played:
            continue
        for side, other, scored, allowed in ((g.home, g.away, g.home_score, g.away_score),
                                             (g.away, g.home, g.away_score, g.home_score)):
            f = form[side]
            f["pf"] += scored
            f["pa"] += allowed
            res = "W" if scored > allowed else "L" if scored < allowed else "T"
            f["results"].append(f"{res} {scored}-{allowed} vs {other}")
    return dict(form)


def _form_line(abbr: str, f: dict | None) -> str:
    if not f or not f["results"]:
        return f"Season so far, {abbr}: no games yet."
    n = len(f["results"])
    return (f"Season so far, {abbr}: {f['pf'] / n:.1f} points scored and {f['pa'] / n:.1f} allowed per game; "
            f"last {min(3, n)}: {', '.join(f['results'][-3:])}.")


def _name(abbr: str) -> str:
    return NFL_TEAMS.get(abbr, {}).get("name", abbr)


def _record(r: tuple[int, int, int] | None) -> str:
    w, l, t = r or (0, 0, 0)
    return f"{w}-{l}" + (f"-{t}" if t else "")


def _injury_lines(rows: list[dict]) -> list[str]:
    if not rows:
        return ["  none listed"]
    lines = [f"  {r['report_status']}: {r['full_name']} ({r['position']}, "
             f"{r['report_primary_injury'] or 'not given'})" for r in rows[:MAX_INJURIES_PER_TEAM]]
    if len(rows) > MAX_INJURIES_PER_TEAM:
        lines.append(f"  and {len(rows) - MAX_INJURIES_PER_TEAM} more")
    return lines


def fact_sheet(g: Game, all_games: list[Game], injuries: dict[tuple[str, int], list[dict]],
               stats: bool = False) -> str:
    recs = records_before(all_games, g.season, g.week)
    site = "neutral site" if g.neutral else f"at {_name(g.home)}"
    lines = [
        f"{g.season} NFL regular season, week {g.week}, {g.gameday}.",
        f"{_name(g.away)} ({g.away}, {_record(recs.get(g.away))}) vs "
        f"{_name(g.home)} ({g.home}, {_record(recs.get(g.home))}), {site}.",
        f"Rest days: {g.away} {g.away_rest}, {g.home} {g.home_rest}."
        + (" Division game." if g.div_game else "")
        + (f" Roof: {g.roof}." if g.roof else ""),
        f"Final injury report, {g.away}:",
        *_injury_lines(injuries.get((g.away, g.week), [])),
        f"Final injury report, {g.home}:",
        *_injury_lines(injuries.get((g.home, g.week), [])),
    ]
    if stats:
        form = form_before(all_games, g.season, g.week)
        lines += [_form_line(g.away, form.get(g.away)), _form_line(g.home, form.get(g.home))]
    return "\n".join(lines)
