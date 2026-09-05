# N4L — National Forecasting League

*Inspired by FiveThirtyEight's NFL forecasting game. Repo and Python package
are named `elogim`; **N4L** is the name the app wears.*

Pick every NFL game each week by sliding a win-probability slider. Score
538-style Brier points (+25 max for a confident correct pick, -75 for a
confident wrong one) and compete on a leaderboard against your friends,
family. Schedules and scores sync automatically
from ESPN; picks lock at kickoff.

## Run locally

```bash
pip install .
python -m elogim.roster "Alex" 1234
python -m elogim.app
```

That command creates a local player unless `.env` has `DATABASE_URL` (the
Neon string). Open http://127.0.0.1:5050, sign in with that name and
4-digit code, and
click **Sync ESPN** to pull the season's results and the current and
upcoming weeks' schedules.

## Deploy and share

See [DEPLOY.md](DEPLOY.md) — the recommended path is **$0/month** on
Render's free tier with a free Neon Postgres database. There is no
self-signup: an admin adds each player to the roster with a 4-digit code,
and players sign in by tapping their name and entering that code. Everyone's
picks and season points are tracked on the leaderboard.

## Tests

```bash
pip install pytest
pytest tests/
```

That runs against SQLite. The app is deployed on PostgreSQL, so run it there
too before shipping anything that touches the schema — a scratch database,
never a real one, since the fixtures drop every table:

```bash
createdb elogim_test
TEST_DATABASE_URL=postgresql://localhost/elogim_test pytest tests/
```

CI runs both on every push. See DEPLOY.md for `python -m elogim.reconcile`,
which reports what a deployed database and the code disagree about.

## Attribution and scope

N4L is a private, free game among friends. It is **not affiliated with,
endorsed by, or sponsored by** the NFL, any NFL club, FiveThirtyEight, or
ESPN. Team names appear nominatively; club logos are deliberately not used.

Historical data and the Elo methodology come from FiveThirtyEight (MIT, notice
retained at [`og/LICENSE`](og/LICENSE)); recent seasons come from nflverse;
live scores come from ESPN. Full details, including one unresolved licensing
question, are in [NOTICE.md](NOTICE.md).

This project itself is MIT licensed — see [LICENSE](LICENSE).
