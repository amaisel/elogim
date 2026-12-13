"""Load the frozen snapshot and replay Elo to get each game's pregame odds."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

from elogim.backfill import HIST_TEAM_MAP, TEAM_MAP, replay_538_csv
from elogim.elo import HOME_ADVANTAGE, INITIAL_ELO, game_shift, regress_to_mean, win_probability

DATA_DIR = Path(__file__).parent / "data"

# nflverse abbreviations -> the app's
_ABBR = {**HIST_TEAM_MAP, **TEAM_MAP}


def team(abbr: str) -> str:
    return _ABBR.get(abbr, abbr)


@dataclass
class Game:
    game_id: str
    season: int
    game_type: str
    week: int
    gameday: str
    gametime: str
    away: str
    home: str
    neutral: bool
    away_rest: int | None
    home_rest: int | None
    div_game: bool
    roof: str
    home_moneyline: int | None
    away_moneyline: int | None
    spread_line: float | None
    away_score: int | None = None
    home_score: int | None = None
    elo_home: float = 0.0  # pregame ratings, set by replay()
    elo_away: float = 0.0
    elo_prob: float = 0.5  # pregame home win probability from the app's engine
    extra: dict = field(default_factory=dict)

    @property
    def played(self) -> bool:
        return self.home_score is not None and self.away_score is not None

    @property
    def outcome(self) -> float | None:
        """1 if home won, 0 if away won, None if unplayed or tied (ties are not scored)."""
        if not self.played or self.home_score == self.away_score:
            return None
        return 1.0 if self.home_score > self.away_score else 0.0


def _int(v: str) -> int | None:
    return int(v) if v not in ("", "NA", None) else None


def _float(v: str) -> float | None:
    return float(v) if v not in ("", "NA", None) else None


def load_games(path: Path | None = None) -> list[Game]:
    path = path or DATA_DIR / "games.csv"
    games = []
    with open(path) as f:
        for r in csv.DictReader(f):
            games.append(Game(
                game_id=r["game_id"],
                season=int(r["season"]),
                game_type=r["game_type"],
                week=int(r["week"]),
                gameday=r["gameday"],
                gametime=r["gametime"],
                away=team(r["away_team"]),
                home=team(r["home_team"]),
                neutral=r["location"] == "Neutral",
                away_rest=_int(r["away_rest"]),
                home_rest=_int(r["home_rest"]),
                div_game=r["div_game"] == "1",
                roof=r["roof"],
                home_moneyline=_int(r["home_moneyline"]),
                away_moneyline=_int(r["away_moneyline"]),
                spread_line=_float(r["spread_line"]),
                away_score=_int(r["away_score"]),
                home_score=_int(r["home_score"]),
            ))
    games.sort(key=lambda g: (g.season, g.gameday, g.gametime, g.game_id))
    return games


def replay(games: list[Game]) -> list[Game]:
    """Set elo_home/elo_away/elo_prob on every game from ratings known before it.

    Starts from the app's own 1920-2020 replay of 538's history, then steps
    through the snapshot in kickoff order, reverting between seasons exactly
    as elogim.backfill does. Each game's probability uses only results that
    finished before it, so it is a fair pregame baseline.
    """
    ratings = replay_538_csv()
    season = None
    for g in games:
        if g.season != season:
            for t in ratings:
                ratings[t] = regress_to_mean(ratings[t])
            season = g.season
        rh = ratings.setdefault(g.home, INITIAL_ELO)
        ra = ratings.setdefault(g.away, INITIAL_ELO)
        g.elo_home, g.elo_away = rh, ra
        g.elo_prob = win_probability(rh, ra, neutral=g.neutral)
        if g.played:
            hfa = 0 if g.neutral else HOME_ADVANTAGE
            shift = game_shift(rh - ra + hfa, g.home_score, g.away_score)
            ratings[g.home] = rh + shift
            ratings[g.away] = ra - shift
    return games


def market_prob(g: Game) -> float | None:
    """Home win probability implied by the moneylines, with the bookmaker's margin removed."""
    if g.home_moneyline is None or g.away_moneyline is None:
        return None

    def implied(ml: int) -> float:
        return 100 / (ml + 100) if ml > 0 else -ml / (-ml + 100)

    h, a = implied(g.home_moneyline), implied(g.away_moneyline)
    return h / (h + a)


def season_games(season: int = 2026, weeks: tuple[int, int] = (1, 13), played_only: bool = True) -> list[Game]:
    """The backtest set: regular-season games of one season, replayed for Elo."""
    games = replay(load_games())
    out = [
        g for g in games
        if g.season == season and g.game_type == "REG" and weeks[0] <= g.week <= weeks[1]
    ]
    return [g for g in out if g.played] if played_only else out
