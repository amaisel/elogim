"""The Elo maths, checked against FiveThirtyEight's own reference.

og/forecast.py is 538's published model, vendored unchanged. These tests pin
our rating update to it, so the README's "538's methodology" stays true:
the margin-of-victory multiplier uses the winner's signed Elo difference
(an upset moves ratings more than a favourite's win), and a tie still moves
ratings toward the underdog.
"""

import csv
import math
from pathlib import Path

import pytest

from elogim.elo import game_shift, update_ratings

OG = Path(__file__).resolve().parent.parent / "og" / "data"


def _538_shift(elo_diff: float, score1: int, score2: int) -> float:
    """og/forecast.py's update, transcribed for one game (team1's shift)."""
    result1 = 1.0 if score1 > score2 else (0.0 if score1 < score2 else 0.5)
    prob1 = 1.0 / (math.pow(10.0, (-elo_diff / 400.0)) + 1.0)
    pd = abs(score1 - score2)
    mult = math.log(max(pd, 1) + 1.0) * (
        2.2 / (1.0 if result1 == 0.5 else ((elo_diff if result1 == 1.0 else -elo_diff) * 0.001 + 2.2))
    )
    return 20 * mult * (result1 - prob1)


@pytest.mark.parametrize(
    "elo_diff, score1, score2",
    [
        (200, 10, 30),  # big favourite loses: an upset
        (200, 30, 10),  # big favourite wins
        (-150, 27, 3),  # underdog wins big
        (0, 17, 14),
        (200, 20, 20),  # tie, favourite at home
        (-80, 13, 13),  # tie, underdog at home
    ],
)
def test_game_shift_matches_538_reference(elo_diff, score1, score2):
    assert game_shift(elo_diff, score1, score2) == pytest.approx(_538_shift(elo_diff, score1, score2))


def test_upset_moves_ratings_more_than_an_equal_favourite_win():
    # A 1700 home side losing by 20 must lose more than it gains for
    # winning by 20: the signed multiplier rewards the surprise.
    loss = 1700 - update_ratings(1700, 1500, 10, 30, neutral=True)[0]
    gain = update_ratings(1700, 1500, 30, 10, neutral=True)[0] - 1700
    assert loss > gain * 3.5  # 538: 54.6 vs 13.4; the old abs() rule gave 43.9


def test_tie_moves_ratings_toward_the_underdog():
    home, away = update_ratings(1600, 1400, 20, 20, neutral=True)
    assert home < 1600
    assert away > 1400


def test_replaying_538_history_reproduces_their_probabilities():
    """With 538's own parameters (HFA 65, revert toward 1505), stepping
    through their game file with game_shift must reproduce the elo_prob1
    column they published: a check on the whole update, not one game.

    The worst-game bound starts in 2000: earlier seasons hold franchise
    quirks 538 hand-seeded (1920s clubs, the 1945 wartime mergers, the 1999
    Browns restarting at expansion strength) that no update rule reproduces."""
    teams = {r["team"]: [float(r["elo"]), None] for r in csv.DictReader(open(OG / "initial_elos.csv"))}
    total, n, worst = 0.0, 0, 0.0
    for g in csv.DictReader(open(OG / "nfl_games.csv")):
        season = int(g["season"])
        for t in (g["team1"], g["team2"]):
            team = teams.setdefault(t, [1500.0, None])
            if team[1] and team[1] != season:
                team[0] -= (team[0] - 1505) / 3
            team[1] = season
        if g["score1"] == "":
            continue
        t1, t2 = teams[g["team1"]], teams[g["team2"]]
        diff = t1[0] - t2[0] + (0 if g["neutral"] == "1" else 65)
        prob = 1 / (1 + 10 ** (-diff / 400))
        err = abs(prob - float(g["elo_prob1"]))
        total, n = total + err, n + 1
        if season >= 2000:
            worst = max(worst, err)
        shift = game_shift(diff, int(g["score1"]), int(g["score2"]))
        t1[0] += shift
        t2[0] -= shift
    assert n > 16000
    assert total / n < 0.002
    assert worst < 0.05
