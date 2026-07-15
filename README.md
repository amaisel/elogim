# elogim

NFL Elo Game, Inspired by FiveThirtyEight.

Pick every NFL game each week by sliding a win-probability slider. Score
538-style Brier points (+25 max for a confident correct pick, -75 for a
confident wrong one) and compete on a leaderboard against your friends,
family, and the 538 Elo model. Schedules and scores sync automatically
from ESPN; picks lock at kickoff.

## Run locally

```bash
pip install .
python -m elogim.app
```

Open http://127.0.0.1:5050, sign in with any name, and click **Sync ESPN**
to pull the current week's schedule.

## Deploy and share

See [DEPLOY.md](DEPLOY.md) — the recommended path is **$0/month** on
Render's free tier with a free Neon Postgres database. Players sign in
with just a username (optionally gated by a shared invite code), and
everyone's picks and season points are tracked on the leaderboard.

## Tests

```bash
pip install pytest
pytest tests/
```
