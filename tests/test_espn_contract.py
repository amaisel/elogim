"""Does ESPN still answer the shape elogim.espn reads?

Every other test in this suite stubs ESPN, which is right -- CI must not go
red because a third party is having an afternoon. But a stub can only ever
confirm we still parse our own fixture. The day ESPN renames a field, the
whole suite stays green and the live site quietly stops syncing.

So this file makes exactly one real call, and only when asked:

    ELOGIM_LIVE_ESPN=1 pytest tests/test_espn_contract.py -v

It asserts the fields fetch_week actually dereferences (elogim/espn.py:70-102)
are present and the right shape -- not the values, which change by the minute.
"""

import os
from datetime import datetime

import pytest

pytestmark = [
    pytest.mark.live_espn,
    pytest.mark.skipif(
        not os.environ.get("ELOGIM_LIVE_ESPN"),
        reason="live ESPN check: set ELOGIM_LIVE_ESPN=1 to run",
    ),
]

# A season that is over and can never change, so the assertions below are
# about the response's shape rather than about what happened last Sunday.
SETTLED_SEASON = 2024
SETTLED_WEEK = 1


@pytest.fixture(scope="module")
def raw():
    """The scoreboard payload, before elogim.espn has interpreted it.

    Borrows the module's own URL and HEADERS rather than restating them.
    Restating them is how this file missed the thing it existed to catch:
    it sent no User-Agent, ESPN answers 403 to the requests default, and a
    block would have surfaced here as "the envelope has changed" -- or as
    nothing at all, since the file is opt-in. Reaching ESPN the way the app
    reaches it is part of the contract.
    """
    import requests

    from elogim.espn import HEADERS, SCOREBOARD_URL

    resp = requests.get(
        SCOREBOARD_URL,
        params={"seasontype": 2, "week": SETTLED_WEEK, "dates": SETTLED_SEASON},
        headers=HEADERS,
        timeout=20,
    )
    assert resp.status_code != 403, (
        "ESPN returned 403 -- the client is being blocked, not the payload "
        "changed. Check elogim.espn.USER_AGENT."
    )
    resp.raise_for_status()
    return resp.json()


def test_the_payload_still_carries_a_list_of_events(raw):
    assert "events" in raw, "no events key: the endpoint's envelope has changed"
    assert raw["events"], f"week {SETTLED_WEEK} of {SETTLED_SEASON} came back empty"


def test_every_field_the_parser_dereferences_is_present(raw):
    """These are exactly the lookups in fetch_week. A missing one is a
    KeyError on the live site, not a degraded feature."""
    for event in raw["events"]:
        assert str(event["id"])
        assert event["date"]
        assert event["status"]["type"]["name"]

        comp = event["competitions"][0]
        sides = {c["homeAway"]: c for c in comp["competitors"]}
        assert set(sides) == {"home", "away"}, f"unexpected sides: {sorted(sides)}"
        for side in sides.values():
            assert side["team"]["abbreviation"]
            # Scores are read only once a game is past STATUS_SCHEDULED, and
            # this season is long finished, so they must all be here.
            assert str(side["score"]).isdigit()


def test_kickoffs_still_parse_as_timestamps(raw):
    """`date` is stored verbatim and later fed to the browser's Date(). A
    format change would show every kickoff as "Invalid Date"."""
    for event in raw["events"]:
        stamp = event["date"].replace("Z", "+00:00")
        assert isinstance(datetime.fromisoformat(stamp), datetime)


def test_the_parser_makes_sense_of_the_real_response():
    """The end-to-end version: run our own code against the live endpoint and
    check what comes out, including that every abbreviation still maps onto a
    team we know about."""
    from elogim.data import NFL_TEAMS
    from elogim.espn import fetch_week

    games = fetch_week(SETTLED_SEASON, SETTLED_WEEK, season_type=2)

    assert games, "fetch_week returned nothing for a settled week"
    for game in games:
        assert game["home_team"] in NFL_TEAMS, game["home_team"]
        assert game["away_team"] in NFL_TEAMS, game["away_team"]
        assert game["home_score"] is not None and game["away_score"] is not None
        assert game["status"].startswith("STATUS_")
        assert isinstance(game["neutral"], bool)
