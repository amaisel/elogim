# N4L — National Forecasting League

[![tests](https://github.com/amaisel/elogim/actions/workflows/tests.yml/badge.svg)](https://github.com/amaisel/elogim/actions/workflows/tests.yml)

*Inspired by FiveThirtyEight's NFL forecasting game. Repo and Python package
are named `elogim`; **N4L** is the name the app wears.*

Pick every NFL game each week by sliding a win-probability slider. Score
538-style Brier points (+25 max for a confident correct pick, -75 for a
confident wrong one) and compete on a leaderboard against friends and
family. Schedules and scores sync automatically from ESPN, and picks lock at
kickoff.

<p align="center">
  <img src="docs/images/desktop.png" alt="The week's matchups with probability sliders, the leaderboard and Elo power rankings" width="72%">
  <img src="docs/images/phone.png" alt="The same slate on a phone" width="22%">
</p>
<p align="center"><sub>Screenshots use test data and made-up players.</sub></p>

## How it's built

- **Flask on Render's free tier** (its native Python runtime) with a
  **Neon PostgreSQL** database; SQLite locally and in the fast test leg. A
  Dockerfile is included for other hosts.
- **Scoring is 538's Brier rule against a reimplemented Elo model.** The
  rating update follows FiveThirtyEight's published code, and a test replays
  538's game history to check it reproduces their probabilities; home-field
  advantage and the between-season reversion target are tuned differently
  (see [`elogim/elo.py`](elogim/elo.py)). Ties aren't scored, as in 538's
  game, but playoff points aren't doubled. The model's pre-game line is
  frozen before a result updates the ratings, so a finished game shows the
  forecast the model actually made, not one that has already absorbed the
  outcome.
- **Sync is externally scheduled.** GitHub's scheduled workflows were measured
  firing a `*/10` cron a median of about 44 minutes apart over one night,
  which let the free instance sleep and scores go stale. Syncing moved to an
  external cron, a daily watchdog re-arms that cron if it disables itself, and
  a freshness alarm can fail loudly if ESPN data stops moving (it is paused for now,
  after it fired more often than it found real problems). The reasoning is in the
  workflow headers and [DEPLOY.md](DEPLOY.md).
- **Over 500 test cases** in the SQLite and PostgreSQL suite, plus a Playwright
  suite for the slider, save-and-retry and phone layout, and an opt-in
  contract test against the live ESPN endpoint.

The game itself is invite-only: there is no self-signup, and an admin adds
each player with a 4-digit code. This repository is the code, not a way in.

## Engineering decisions

- **Keep newer picks when a retry arrives late.** A browser pick carries the saved pick
  it was based on. If a newer pick from another device now exists, the app
  rejects the stale edit, returns the current value and explains the conflict.
  Legacy updates without a base retain last-write-wins behavior. A retry of an already
  saved pick can also be acknowledged after kickoff. See [PR #26](https://github.com/amaisel/elogim/pull/26).
- **Isolate player sessions and preserve game deadlines.** [Multiplayer
  browser tests](tests/e2e/test_multiplayer.py) drive two signed-in sessions
  against the same slate to check separate picks and reveal behavior.
- **Keep the deployed database consistent with the code.** The
  [reconciliation command](elogim/reconcile.py) reports schema drift by default.
  Applying migrations requires `--apply`, and deleting retired prediction
  rows also requires `--drop-retired-models`.
- **Make synchronization observable.** The daily watchdog can
  re-enable an external sync job disabled after repeated failures. The freshness alarm is currently paused after
  excessive false alerts; [DEPLOY.md](DEPLOY.md) records the deployment
  tradeoffs.

To see the application without access to the private league, use the
screenshots above (synthetic data) or run the local or browser-test setup
below. The browser tests use a synthetic slate with kickoffs relative to
the test run, plus mocked ESPN data.

## Results: can an LLM beat Elo?

Not measurably, so far. A side experiment backtests language models against
the app's own Elo model and the betting market, scored with the league's 538
points. Over 750 regular-season games from 2024 through week 14 of 2026, one
model pass per game:

| Forecaster | 538 points | vs Elo, 95% interval |
|---|---:|---|
| Betting market | 3,229 | +641 (+160 to +1,135) |
| gpt-oss-120b, given Elo's odds | 2,810 | +222 (-112 to +555) |
| Elo | 2,588 | |
| gpt-oss-120b, facts only | 2,487 | -101 (-745 to +544) |

The betting market beat Elo. gpt-oss-120b, given Elo's odds as a starting
point, came out ahead, but by a gap that chance could explain. Its lead also
leans on one unusually high 2026 run, the best of six: averaging the five
other runs' answers for each game in weeks 1 to 13 instead cuts it to +150
(-173 to +483). The write-up covers the
setup, leakage controls, repeated runs, two other models on a smaller set,
and limits: [forecaster/README.md](forecaster/README.md).

## How it was built: with coding agents, under review

Most of the code was written by coding agents (Claude Code, plus a couple of
Cursor commits) working from my specs, with me as the reviewer and the one
who merges. The parts I'd point to are the guardrails around that, not the
agents themselves:

- **Spec, then plan, then code.** Larger changes started as a written design
  and a step-by-step plan before any code; a few are kept in
  [`docs/archive/superpowers/`](docs/archive/superpowers/).
- **Tests are the contract.** Fixes come with a test that pins the behaviour,
  and CI runs the suite on SQLite and PostgreSQL plus the browser suite.
  The Postgres leg exists because a schema change once passed every local
  test and still missed the deployed database (see the header of
  [`tests.yml`](.github/workflows/tests.yml)).
- **Independent review before merge.** PRs got a separate review pass that
  read the diff cold, and the follow-ups it found were tracked to closure
  ([example](docs/archive/superpowers/2026-08-18-follow-ups.md)).
- **Comments explain why.** The long comments in the code are deliberate:
  they record the failure each rule prevents, so the next agent (or person)
  doesn't undo it.

## Run locally

From the checkout root, use Python 3.10 or newer (3.11 or newer for the
tests). For local SQLite, leave `DATABASE_URL` unset in both your shell
and the checkout's `.env`. The roster command also reads that file and
resets the code if the name already exists.

```bash
pip install -e .
python -m elogim.backfill      # seed team ratings from history (downloads recent seasons)
python -m elogim.roster "Alex" 1234
python -m elogim.app
```

Install it editable (`-e`), from the checkout: the backfill reads 538's
historical game file from `og/data/`, which isn't packaged. Skip the backfill
and every team starts at a flat 1500, so the model just picks the home team.
Open http://127.0.0.1:5050, sign in with that name and
4-digit code, and click **Sync ESPN** to pull the season's results, the week in progress, and
the next couple of weeks' schedules.

## Deploy and share

See [DEPLOY.md](DEPLOY.md) — the recommended path is **$0/month** on
Render's free tier with a free Neon Postgres database. There is no
self-signup: an admin adds each player to the roster with a 4-digit code,
and players sign in with their name and that code (a phone that has signed in
before only asks for the code). Everyone's
picks and season points are tracked on the leaderboard.

## Tests

```bash
pip install -e ".[test]"
pytest tests/
```

That runs against SQLite. The slider display checks that use Node.js skip
themselves if `node` isn't on your path.

The app is deployed on PostgreSQL, so run it there
too before shipping anything that touches the schema — a scratch database,
never a real one, since the fixtures drop every table:

```bash
pip install -e ".[postgres,test]"
createdb elogim_test
TEST_DATABASE_URL=postgresql://localhost/elogim_test pytest tests/
```

The pick slider, the save-and-retry, the sync button and the phone layout are
only testable in a browser, so those live in `tests/e2e` and need Playwright:

```bash
pip install -e ".[test,e2e]"
playwright install chromium
pytest tests/e2e
```

Without Playwright installed that directory ignores itself, so a plain
`pytest tests/` stays green — and stays fast.

One test is deliberately *not* run by default: `tests/test_espn_contract.py`
makes a real call to ESPN and checks the response still has the fields
`elogim/espn.py` reads. Everything else stubs ESPN, which means a field ESPN
renames would leave the whole suite green and the live site silently not
syncing. Run it when a sync looks wrong:

```bash
ELOGIM_LIVE_ESPN=1 pytest tests/test_espn_contract.py
```

CI runs the SQLite and PostgreSQL legs plus the browser suite on every push.
See DEPLOY.md for `python -m elogim.reconcile`, which reports what a deployed
database and the code disagree about.

## Attribution and scope

N4L is a free, invite-only game among friends and family. It is **not affiliated with,
endorsed by, or sponsored by** the NFL, any NFL club, FiveThirtyEight, or
ESPN. Team names appear nominatively; club logos are deliberately not used.

Historical data and the Elo update rule come from FiveThirtyEight (MIT, notice
retained at [`og/LICENSE`](og/LICENSE)); recent seasons come from nflverse;
live scores come from ESPN. Full details, including the terms for each nflverse
source, are in [NOTICE.md](NOTICE.md).

This project itself is MIT licensed — see [LICENSE](LICENSE).
