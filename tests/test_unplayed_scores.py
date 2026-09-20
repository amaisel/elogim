"""A game nobody played must not wear a score.

ESPN does not leave the score off a game it has not played. It sends
`score: "0"`. Measured against the live scoreboard on 2026-09-20, every one of
the 31 unplayed events in the 2026 season so far carried "0" rather than a
null, across preseason, regular season and postseason requests:

    state  status                 score
    pre    STATUS_SCHEDULED       ('0', '0')   x31

What kept that out of the database was one line in fetch_week, which read the
score for anything that was not STATUS_SCHEDULED. That was enough for as long
as the card asked `completed` before showing a score -- a postponed game stored
0-0, and nobody ever saw it. Asking has_score instead makes the stored 0-0
visible, so a game that was called off now renders "0 - 0" as though it had
been played to a scoreless finish.

The four statuses that actually occurred in that live scan were
STATUS_SCHEDULED, STATUS_IN_PROGRESS, STATUS_DELAYED and STATUS_FINAL, so
these tests use the two the scan could not produce on a healthy Sunday --
postponed and canceled -- alongside the ones it did.
"""

import pytest

from elogim.espn import fetch_week


def _payload(status_name, state, score="0", completed=False):
    """One scoreboard event, shaped like the live response this was built from.

    Trimmed to the keys fetch_week reads, with the nesting kept exactly as
    ESPN sends it: the status that decides everything hangs off the event, and
    the competitors hang off competitions[0].
    """
    return {
        "events": [
            {
                "id": "401872950",
                "date": "2026-09-20T20:25Z",
                "status": {
                    "clock": 0.0,
                    "displayClock": "0:00",
                    "period": 0,
                    "type": {
                        "name": status_name,
                        "state": state,
                        "completed": completed,
                        "shortDetail": status_name.replace("STATUS_", "").title(),
                    },
                },
                "competitions": [
                    {
                        "neutralSite": False,
                        "competitors": [
                            {
                                "id": "14",
                                "homeAway": "home",
                                "team": {"abbreviation": "LAR"},
                                "score": score,
                            },
                            {
                                "id": "19",
                                "homeAway": "away",
                                "team": {"abbreviation": "NYG"},
                                "score": score,
                            },
                        ],
                    }
                ],
            }
        ]
    }


@pytest.fixture
def espn(monkeypatch):
    """fetch_week against a payload we choose, with its real parsing intact."""

    def fetch(payload):
        monkeypatch.setattr(
            "elogim.espn._fetch_with_retry", lambda params, timeout=15: payload
        )
        return fetch_week(2026, 3, 2)[0]

    return fetch


@pytest.mark.parametrize(
    "status_name,state",
    [
        # The live scan's own case: ESPN already sends "0" here.
        ("STATUS_SCHEDULED", "pre"),
        # A game called off. state is "post" because ESPN is done with it, which
        # is why neither the old status test nor _live_state catches it.
        ("STATUS_POSTPONED", "post"),
        ("STATUS_CANCELED", "post"),
    ],
)
def test_a_game_that_was_never_played_has_no_score(espn, status_name, state):
    game = espn(_payload(status_name, state))

    assert game["status"] == status_name
    assert game["home_score"] is None
    assert game["away_score"] is None
    # And nothing to show a clock for either.
    assert game["live"] is None


@pytest.mark.parametrize(
    "status_name,state,score,expected",
    [
        ("STATUS_FINAL", "post", "0", 0),
        ("STATUS_FINAL", "post", "24", 24),
        # In progress, which is where a live 0-0 is not only legitimate but the
        # first thing every game shows. Two of the four games in progress during
        # the live scan were sitting at 0-0 in the first quarter.
        ("STATUS_IN_PROGRESS", "in", "0", 0),
        ("STATUS_IN_PROGRESS", "in", "17", 17),
        # A game ESPN has stopped the clock on but not finished. Its score is
        # real -- a suspended game has been played up to that point.
        ("STATUS_DELAYED", "in", "23", 23),
        ("STATUS_SUSPENDED", "in", "7", 7),
    ],
)
def test_a_game_that_started_keeps_the_score_it_earned(
    espn, status_name, state, score, expected
):
    game = espn(_payload(status_name, state, score=score))

    assert game["home_score"] == expected
    assert game["away_score"] == expected


def test_the_card_for_a_postponed_game_shows_no_score(tmp_path, monkeypatch):
    """End to end, because has_score is the thing that made this visible.

    The template renders "@" for a game with nothing to show, and the score
    only where has_score says there is one. A postponed game belongs in the
    first group, and before the fetch_week guard was made positive it landed
    in the second.
    """
    import elogim.data as data

    monkeypatch.setattr(data, "DATABASE_URL", "")
    monkeypatch.setattr(data, "DB_PATH", tmp_path / "test.db")
    data.init_db()
    db = data.get_db()

    monkeypatch.setattr(
        "elogim.espn._fetch_with_retry",
        lambda params, timeout=15: _payload("STATUS_POSTPONED", "post"),
    )
    from elogim.espn import sync_week

    sync_week(db, 2026, 3)

    game = data.get_week_games(db, 2026, 3)[0]
    assert game["home_score"] is None
    assert game["has_score"] is False
    assert game["live"] is None
    db.close()
