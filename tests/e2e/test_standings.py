"""The scoreboard, the leaderboard, and getting between weeks.

The arithmetic behind these numbers is settled in tests/test_multiuser.py and
tests/test_regular_season.py. What is only visible here is whether the table
puts them in the right cells, in the right order, with the right row picked
out as yours -- the difference between a correct total and a correct total
nobody can read.
"""

from elogim.data import get_db

from .conftest import ALEX, RILEY, RILEY_CODE, SAM, sign_in


def _row(pg, username):
    return pg.locator(f".leaderboard-table tbody tr:has-text('{username}')")


def test_the_leaderboard_ranks_on_the_season_and_marks_your_row(page, slate):
    """Alex called the finished game at 80% on the winner (+21.0); Sam had the
    losing side at 65% (-17.3). So Alex leads, and Alex is the one signed in."""
    sign_in(page, slate)

    names = page.locator(".leaderboard-table tbody tr td:nth-child(2)").all_inner_texts()
    assert names[0].startswith(ALEX), f"leaderboard not ranked on the season: {names}"

    assert "me" in (_row(page, ALEX).get_attribute("class") or "")
    assert "me" not in (_row(page, SAM).get_attribute("class") or "")


def test_a_graded_pick_lands_in_both_the_week_and_the_season_column(page, slate):
    """One "Pts" column could never say whether it meant the week or the year.
    With a single graded week the two agree, which is the check: if the week
    column silently held the season total, or vice versa, they would not."""
    sign_in(page, slate)

    alex = _row(page, ALEX)
    assert alex.locator(".week-pts").inner_text() == "21.0"
    assert alex.locator(".season-pts").inner_text() == "21.0"
    assert alex.locator("td:nth-child(3)").inner_text() == "1-0"

    sam = _row(page, SAM)
    assert sam.locator(".week-pts").inner_text() == "-17.3"
    assert sam.locator("td:nth-child(3)").inner_text() == "0-1"


def test_the_best_score_of_the_week_is_picked_out(page, slate):
    """Who won the week is the other half of the question the table answers."""
    sign_in(page, slate)

    assert "week-best" in (_row(page, ALEX).locator(".week-pts").get_attribute("class") or "")
    assert "week-best" not in (_row(page, SAM).locator(".week-pts").get_attribute("class") or "")


def test_a_player_with_no_graded_picks_reads_as_a_dash_not_a_zero(page, slate):
    """Riley has not picked anything. Zero points is a score; no score is not,
    and they are very different things on a Monday."""
    sign_in(page, slate)

    assert _row(page, "Riley").locator(".week-pts").inner_text() == "–"


def test_the_scoreboard_counts_your_graded_picks_not_your_open_ones(page, slate):
    """Alex has picks on three games but only one has been graded."""
    sign_in(page, slate)

    tiles = page.locator(".scoreboard-banner").inner_text()
    assert "1/1" in tiles, f"scoreboard is counting ungraded picks: {tiles}"
    assert "21.0" in tiles


def test_the_strip_says_where_you_stand(page, slate):
    """The one number the strip did not carry. Alex leads three players."""
    sign_in(page, slate)

    rank = page.locator(".score-item:has-text('Your Rank')")
    assert rank.count() == 1
    assert rank.locator(".value").inner_text().replace("\n", "") == "1/3"


def test_a_player_who_has_picked_nothing_still_has_a_rank(page, slate):
    """get_leaderboard selects FROM users with a LEFT JOIN onto picks, so
    everyone on the roster is ranked whether they have played or not. Riley has
    no picks at all and is still ranked -- which also means the "no rank"
    branch in the template is defensive rather than reachable, and the strip's
    tile count cannot go odd the way I first assumed.

    Second, not third: Sam backed the losing side at 65% for -17.3, and under
    Brier scoring having made no pick at all beats having been confidently
    wrong."""
    sign_in(page, slate, RILEY, RILEY_CODE)

    rank = page.locator(".score-item:has-text('Your Rank')")
    assert rank.count() == 1
    assert rank.locator(".value").inner_text().replace("\n", "") == "2/3"

    # Four tiles, so the two-column strip on a phone stays square.
    assert page.locator(".score-item").count() % 2 == 0


def test_the_hide_control_is_absent_when_nothing_is_finished(page, slate):
    """A button that would hide nothing is just a button to wonder about."""
    conn = get_db()
    conn.execute(
        "UPDATE games SET completed = 0, home_score = NULL, away_score = NULL "
        "WHERE season = ?",
        (slate.season,),
    )
    conn.commit()
    conn.close()

    sign_in(page, slate)
    assert page.locator("#hide-finished").count() == 0


def test_hiding_finished_games_survives_a_trip_to_the_standings(phone, slate):
    """The two preferences live side by side in sessionStorage, so the obvious
    way to break either is to change the other."""
    sign_in(phone, slate)
    phone.click("#hide-finished")
    assert phone.locator(".game-card.completed").first.is_hidden()

    phone.click(".pane-tab[data-pane=standings]")
    phone.click(".pane-tab[data-pane=picks]")

    assert phone.locator(".game-card.completed").first.is_hidden()
    assert phone.locator("#hide-finished").get_attribute("aria-pressed") == "true"


def test_finished_games_can_be_put_away_and_the_choice_sticks(page, slate):
    """Mid-week the slate is half results, sitting in kickoff order between you
    and anything still pickable. Opt-in, so the default stays chronological."""
    sign_in(page, slate)
    total = page.locator(".game-card").count()
    finished = page.locator(".game-card.completed").count()
    assert finished, "the fixture has no finished game to hide"

    page.click("#hide-finished")
    assert page.locator(".game-card:visible").count() == total - finished
    assert page.locator("#hide-finished").get_attribute("aria-pressed") == "true"
    assert "Show finished" in page.locator("#hide-finished").inner_text()

    # Survives the reload the page performs on itself every minute.
    page.reload()
    page.wait_for_selector(".game-card", state="attached")
    assert page.locator(".game-card.completed").first.is_hidden()

    page.click("#hide-finished")
    assert page.locator(".game-card:visible").count() == total


def test_the_power_rankings_are_ordered_and_the_model_line_is_on_every_card(page, slate):
    sign_in(page, slate)

    ratings = [
        int(cell.split()[0])
        for cell in page.locator(".ratings-table:not(.leaderboard-table) tbody td:nth-child(3)")
        .all_inner_texts()
    ]
    assert ratings == sorted(ratings, reverse=True), "power rankings are not in order"

    cards = page.locator(".game-card").count()
    assert page.locator(".model-line").count() == cards


def test_the_week_pills_navigate_and_mark_where_you_are(page, slate, espn):
    """One strip, and the pill for the week you are on is the current page."""
    sign_in(page, slate)

    active = page.locator(".week-nav a.active")
    assert active.count() == 1
    assert active.get_attribute("aria-current") == "page"
    assert active.get_attribute("href") == "/week/1"


def test_a_week_with_no_games_says_so_rather_than_looking_broken(page, slate):
    """An empty slate and a failed sync look identical unless the page says
    which it is."""
    sign_in(page, slate)
    page.goto(slate.url("/week/5"))

    empty = page.locator(".empty-state")
    assert empty.is_visible()
    assert "No games scheduled" in empty.inner_text()


def test_the_ratings_api_answers_with_every_team(page, slate):
    """/api/ratings has no caller in the app -- it is there for anyone poking
    at their own data, so it should at least be correct."""
    sign_in(page, slate)

    payload = page.evaluate(
        "async () => (await fetch('/api/ratings')).json()"
    )
    ratings = payload["ratings"] if isinstance(payload, dict) else payload
    assert len(ratings) == 32
    values = [team["elo"] for team in ratings]
    assert values == sorted(values, reverse=True)
