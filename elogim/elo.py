import math

"""
Elo rating engine for NFL teams.

Based on FiveThirtyEight's NFL Elo model:
- K-factor of 20
- Home field advantage of 48 Elo points (~2.6 point spread)
- Margin of victory multiplier
- Mean reversion between seasons (1/3 toward 1500)
"""

INITIAL_ELO = 1500
K_FACTOR = 20
HOME_ADVANTAGE = 48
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


def margin_of_victory_multiplier(elo_diff: float, margin: int) -> float:
    """
    FiveThirtyEight-style MOV multiplier.
    Dampens the effect of blowouts and accounts for autocorrelation
    between Elo difference and margin of victory.
    """
    return math.log(abs(margin) + 1) * (2.2 / ((elo_diff * 0.001) + 2.2))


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
    if home_score > away_score:
        result = 1.0
    elif home_score < away_score:
        result = 0.0
    else:
        result = 0.5

    hfa = 0 if neutral else HOME_ADVANTAGE
    expected = win_probability(rating_home, rating_away, neutral)

    elo_diff = abs(rating_home + hfa - rating_away)
    margin = abs(home_score - away_score)
    mov_mult = margin_of_victory_multiplier(elo_diff, margin)

    shift = K_FACTOR * mov_mult * (result - expected)

    return rating_home + shift, rating_away - shift


def regress_to_mean(rating: float) -> float:
    """Apply between-season mean reversion (1/3 toward 1500)."""
    return rating - REVERSION_FACTOR * (rating - INITIAL_ELO)


