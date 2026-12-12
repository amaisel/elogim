"""
Elo rating engine for NFL teams.

The update rule is FiveThirtyEight's classic NFL Elo (og/forecast.py, pinned
by tests/test_elo_math.py): K of 20, and a margin-of-victory multiplier that
uses the winner's signed Elo difference, so an upset moves ratings more than
a favourite's win and a tie still nudges both teams toward each other.

Two parameters differ from that file, on purpose:
- Home-field advantage is 40 Elo points (~1.6 points of spread), not 65.
  Home edges have shrunk since 538 fixed 65; 538's later model used about
  48 plus a travel adjustment. Replaying 2000-2020, 40 scores slightly
  better than 538's published probabilities did.
- Ratings revert 1/3 toward 1500 between seasons (538 used 1505).
"""

import math

INITIAL_ELO = 1500
K_FACTOR = 20
HOME_ADVANTAGE = 40
REVERSION_FACTOR = 1 / 3


def expected_score(rating_a: float, rating_b: float) -> float:
    """Calculate expected win probability for team A against team B."""
    return 1.0 / (1.0 + 10 ** ((rating_b - rating_a) / 400))


def elo_spread(rating_home: float, rating_away: float, neutral: bool = False) -> float:
    """Convert Elo difference to point spread (negative = home favored)."""
    hfa = 0 if neutral else HOME_ADVANTAGE
    diff = rating_home + hfa - rating_away
    return -diff / 25.0


def win_probability(rating_home: float, rating_away: float, neutral: bool = False) -> float:
    """Home team win probability including home field advantage."""
    hfa = 0 if neutral else HOME_ADVANTAGE
    return expected_score(rating_home + hfa, rating_away)


def game_shift(elo_diff: float, home_score: int, away_score: int) -> float:
    """Rating points the home team gains (the away team loses the same).

    elo_diff is home minus away, home-field advantage already included.
    The margin-of-victory multiplier dampens blowouts and corrects for the
    favourite's tendency to win by more: it shrinks as the *winner's* Elo
    edge grows, so upsets count for more. A tie uses a flat multiplier.
    """
    if home_score > away_score:
        result = 1.0
    elif home_score < away_score:
        result = 0.0
    else:
        result = 0.5
    expected = expected_score(elo_diff, 0.0)
    margin = abs(home_score - away_score)
    if result == 0.5:
        autocorr = 2.2
    else:
        winner_diff = elo_diff if result == 1.0 else -elo_diff
        autocorr = 2.2 / (winner_diff * 0.001 + 2.2)
    mov_mult = math.log(max(margin, 1) + 1) * autocorr
    return K_FACTOR * mov_mult * (result - expected)


def update_ratings(
    rating_home: float,
    rating_away: float,
    home_score: int,
    away_score: int,
    neutral: bool = False,
) -> tuple[float, float]:
    """
    Update Elo ratings after a game.

    Returns (new_home_rating, new_away_rating).
    """
    hfa = 0 if neutral else HOME_ADVANTAGE
    shift = game_shift(rating_home + hfa - rating_away, home_score, away_score)
    return rating_home + shift, rating_away - shift


def regress_to_mean(rating: float) -> float:
    """Apply between-season mean reversion (1/3 toward 1500)."""
    return rating - REVERSION_FACTOR * (rating - INITIAL_ELO)


