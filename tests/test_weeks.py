"""Tests for ESPN <-> internal week mapping."""

import pytest

from elogim.weeks import (
    PHASE_PRESEASON,
    PHASE_REGULAR,
    espn_to_internal,
    internal_to_espn,
    is_preseason,
    phase_for,
    playable_week,
    season_type_for,
    week_label,
    week_title,
)


@pytest.mark.parametrize(
    "espn_week,season_type,internal",
    [
        (1, 1, -4),   # Hall of Fame game
        (2, 1, -3),   # Preseason 1
        (3, 1, -2),   # Preseason 2
        (4, 1, -1),   # Preseason 3
        (1, 2, 1),    # Week 1
        (18, 2, 18),  # Week 18
        (1, 3, 19),   # Wild Card
        (4, 3, 22),   # Pro Bowl
        (5, 3, 23),   # Super Bowl
    ],
)
def test_espn_to_internal(espn_week, season_type, internal):
    assert espn_to_internal(espn_week, season_type) == internal


@pytest.mark.parametrize(
    "espn_week,season_type",
    [(1, 1), (2, 1), (3, 1), (4, 1), (1, 2), (18, 2), (1, 3), (4, 3), (5, 3)],
)
def test_round_trip(espn_week, season_type):
    internal = espn_to_internal(espn_week, season_type)
    assert internal_to_espn(internal) == (espn_week, season_type)


def test_season_type_for():
    assert season_type_for(-4) == 1
    assert season_type_for(-1) == 1
    assert season_type_for(1) == 2
    assert season_type_for(18) == 2
    assert season_type_for(19) == 3
    assert season_type_for(23) == 3


def test_is_preseason():
    assert is_preseason(-1)
    assert not is_preseason(1)
    assert not is_preseason(23)


def test_phase_for():
    assert phase_for(-1) == PHASE_PRESEASON
    assert phase_for(1) == PHASE_REGULAR
    assert phase_for(23) == PHASE_REGULAR


def test_week_label():
    assert week_label(-4) == "HOF"
    assert week_label(-3) == "PRE 1"
    assert week_label(-1) == "PRE 3"
    assert week_label(5) == "Wk 5"
    assert week_label(19) == "WC"
    assert week_label(22) == "PB"
    assert week_label(23) == "SB"


def test_week_title():
    assert week_title(-4) == "Hall of Fame Game"
    assert week_title(-3) == "Preseason Week 1"
    assert week_title(5) == "Week 5 Matchups"
    assert week_title(19) == "Wild Card Round"
    assert week_title(22) == "Pro Bowl"
    assert week_title(23) == "Super Bowl"


def test_playable_week_starts_the_league_at_week_one():
    assert playable_week(-4) == 1
    assert playable_week(-1) == 1
    assert playable_week(1) == 1
    assert playable_week(18) == 18
    assert playable_week(23) == 23
