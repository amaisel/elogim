# Can an LLM beat Elo at N4L?

N4L scores every NFL pick with FiveThirtyEight's Brier points, and the app
ships its own Elo model as the line to beat. This folder asks a narrow
question: if a language model gets the same pre-game facts a fan would have,
does it forecast better than that Elo model, and better than the betting
market?

It is an offline backtest. Nothing here is imported by the web app or writes
to its database.

## Short answer

- **Given Elo's odds as a starting point, gpt-oss-120b scored 795 points
  against Elo's 676**, about 0.6 points a game, and came out ahead in 93% of
  bootstrap resamples. That is a promising sign, not a proven edge: the 95%
  interval still includes zero.
- **On the facts alone, no model reliably beat Elo.** gpt-oss-120b finished
  28 points ahead, with an interval of about plus or minus 350 points.
- **Nothing here is statistically significant at 192 games.** At the gap
  gpt-oss showed, telling it apart from noise would take roughly 390 games,
  about a season and a half.

## How the backtest works

**Games.** Every 2026 regular-season game from weeks 1 to 13: 193 games, of
which 192 are scored (ties aren't scored, as in the app).

**Inputs.** Each game gets a short fact sheet: the two teams, home or
neutral site, rest days, division game, roof, each team's record from
earlier weeks only, and the final injury report for that week (Out,
Doubtful, Questionable, most important positions first).

**Two conditions.**

- `alone`: the fact sheet only.
- `with_elo`: the fact sheet plus Elo's probability, with an instruction to
  adjust it only where the facts justify it.

The two prompts differ only by that Elo line, which a test checks.

**The model's answer** is JSON with a home win probability and one sentence
of reasoning. A reply with no usable number is scored as 50%, which is what
a blank slider is worth in N4L, so a model can't look better by skipping
hard games.

**Scoring.** Each pick earns the league's own points, `25 - 100 * (p - outcome)^2`:
up to +25 for a confident right pick, down to -75 for a confident wrong one,
and 0 for a coin flip. The report also gives the plain Brier score, log
loss, how often the favourite won, and a calibration table.

**Baselines.**

- **N4L Elo:** the app's own rating engine (`elogim/elo.py`), replayed from
  538's history through the snapshot in kickoff order, so each game's line
  uses only results that finished before it.
- **Betting market:** the moneylines nflverse records for each game, turned
  into a probability with the bookmaker's margin removed.

**Uncertainty.** Each comparison with Elo is paired by game: take the
per-game point difference, resample the 192 games with replacement 2,000
times, and read off the middle 95% of the totals.

## Keeping it honest

A backtest on a finished season is only fair if the model can't see, or
remember, how the games went.

- **Nothing post-game reaches a prompt.** The snapshot drops the scores,
  weather readings, the actual starting quarterbacks and the referee before
  any prompt is built. Records count weeks before the game's week, so a
  Thursday result never reaches a Sunday prompt. The betting line is also
  kept out, so the market stays a separate benchmark.
  `tests/test_forecaster.py` checks these guards.
- **Elo can't peek either.** A test checks that the replay sets each game's
  line before that game's result moves the ratings.
- **Memory is tested directly.** `python -m forecaster probe` asks a model
  for the final scores of 20 sampled games with no context. gpt-oss-120b
  claimed none of them (0 right winners, 0 exact scores). Its published
  knowledge cutoff is June 2024, well before this season.
- **Every result names its data.** `data/MANIFEST.json` holds the SHA-256 of
  each downloaded file, and every model run copies those hashes into its header.

## Results

| Forecaster | 538 points | Brier | Log loss | Picked winner | vs Elo, 95% interval | Ahead of Elo in resamples |
|---|---:|---:|---:|---:|---|---:|
| gpt-oss-120b, given Elo's odds (`with_elo`) | 794.9 | 0.2086 | 0.6042 | 66.7% | +119.4 (-45.8 to +277.1) | 93% |
| Betting market (no-vig moneyline) | 731.4 | 0.2119 | 0.6124 | 67.2% | +56.0 (-179.9 to +299.1) | 68% |
| gpt-oss-120b, facts only (`alone`) | 702.9 | 0.2134 | 0.6159 | 65.6% | +27.5 (-319.4 to +380.6) | 57% |
| GPT-6.1 Terra, given Elo's odds (`with_elo`) | 699.3 | 0.2136 | 0.6147 | 66.1% | +23.8 (-93.8 to +149.9) | 64% |
| N4L Elo | 675.5 | 0.2148 | 0.6148 | 65.1% | | |

192 scored games. One of gpt-oss's `alone` replies had no usable number and
scored as 50%. Every run's picks are in `results/`, and `results/report.txt`
has the full report, with calibration tables and each forecaster's worst
misses.

### How sure we are

Not very. Every interval in the table includes zero, so none of these
forecasters is shown to be better than Elo, and the market isn't either.
The ordering is a result to retest, not a ranking.

A few things point the same way, which is why the `with_elo` result is worth
following up:

- **gpt-oss with Elo is the steadiest gain.** It led Elo in both halves of
  the sample (+30 in weeks 1 to 6, +89 in weeks 7 to 13), and its interval is
  much narrower than the `alone` run's, because it mostly makes small changes
  to a decent line rather than starting from scratch.
- **The `alone` result is not stable.** gpt-oss on facts only led Elo by 114
  points in weeks 1 to 6 and trailed it by 86 in weeks 7 to 13. One guess,
  not tested: Elo's early lines lean on last season's ratings, and the
  injury report helps most while those are stale.
- **Sample size is the binding limit.** From the spread of the per-game
  differences, gpt-oss's `with_elo` gap would need about 390 games to clear
  the usual 95% bar if it held at the same size. Terra's smaller gap would
  need several thousand.

### What the models did with Elo's number

The two `with_elo` runs behaved differently.

- **Terra mostly kept Elo's line.** Its median change was about 2
  percentage points, and it moved 5 percentage points or more on 33 of 192
  games.
- **gpt-oss adjusted more.** Its median change was about 5 percentage
  points, and it moved 5 or more on 89 games. Head to head, gpt-oss beat Terra by 96 points
  (95% interval -15 to +207), so this is not a settled difference either.

### Calibration and misses

- **Elo's mid-range picks were off.** Teams Elo gave a 60 to 70% chance won
  only 49% of the time (69 games). The market's buckets, and gpt-oss's
  `with_elo` buckets, sit within a few points of what they said for most
  ranges.
- **The worst LLM misses share a pattern.** All three LLM runs have the
  same two games among their five worst picks: Seattle at Washington and
  Buffalo at New England, where the model marked down a team missing its
  starting quarterback and that team won. Five misses per run are an
  anecdote, not a finding, but they suggest where the injury reasoning
  overreaches.

## Limits

- **192 games**, one season, weeks 1 to 13. See above.
- **Two LLMs, one prompt.** Results could move with the prompt wording, the
  sampling settings, or another run of the same model; each run here is a
  single pass.
- **Terra hasn't been through the leakage probe yet**, so its row should be
  read with that caveat.
- **The fact sheet is thin on purpose.** It has records and injuries but no
  stats, depth charts or news. A model's own background knowledge of rosters
  and coaches is older than the season (gpt-oss's stops in mid-2024).
- **The market baseline is whatever line nflverse recorded** for each game.
  It is a strong reference, but its timing relative to the injury report
  isn't controlled here.
- **Elo here is the app's model**, 538's classic Elo with no quarterback
  adjustment, unlike 538's later version. Beating it is a lower bar than
  beating 538's full model.

## What's next: more games, and picks made before kickoff

The question can't be settled at 192 games, so the next phase adds games in
two ways. Both are wired up; neither has model results yet.

**Two more seasons.** The 2024 and 2025 regular seasons (543 scored games)
both start after gpt-oss-120b's June 2024 knowledge cutoff, so they can be
backtested with the same fact sheets and guards (`--season 2024 --weeks
1-18`). With 2026 that is about 750 games, past the roughly 390 the
`with_elo` gap needs. Any model with a later cutoff, Terra included, has to
pass the memory probe on those seasons first.

The baselines are already in `results/season-2024/` and `results/season-2025/`.
The market beat Elo in both seasons, by 265 points in 2024 (95% interval -40
to +597, 272 games) and by 313 in 2025 (+52 to +559, 271 games). So Elo is a
beatable line and the market is the harder bar.

**Live picks.** From 2026 week 15 on, `python -m forecaster live` asks a
model only about games that haven't kicked off and keeps, with each pick, the
time it was made, the kickoff time, the exact prompt, the snapshot hashes, and
Elo's and the market's numbers at that moment. A pick made before the game
can't come from memory, whatever the model's training date, and the market
line is now timed like the pick. A game already picked is never asked again.
Picks go to `results/live/2026/`, one file per model and condition, and
`report` scores them like a backtest run. `scripts/forecaster_live.sh` runs
this hourly from cron and pushes each batch to the `forecaster-picks` branch,
so every pick has a public timestamp before kickoff.

**What each piece of information is worth.** Four new conditions give the
model one more thing on the same fact sheet, so comparing two runs on the
same games measures that one thing:

| Condition | Adds to the fact sheet | Compare with | Question it answers |
|---|---|---|---|
| `with_market` | the no-vig market probability | the market | Can a model improve on the line? |
| `with_elo_market` | Elo and the market | `with_market` | Does Elo add anything once the market is known? |
| `stats` | points for and against per game, last three results | `alone` | Does recent scoring help without an anchor? |
| `stats_with_elo` | the stats, and Elo | `with_elo` | Do the stats add anything Elo lacks? |

`alone` and `with_elo` are unchanged (a test pins their exact text), so the
saved runs stay comparable. The stats only count earlier weeks. For the
market conditions, the backtest's line is the one nflverse recorded, which
may come after the injury report; live picks use the line at the moment of
the pick.

**Also still to do:**

- **Week 14** for the 2026 models (`--weeks 1-14` resumes and asks only the
  15 new games).
- **Repeated runs.** Five gpt-oss passes per condition (`run --repeats 5`,
  scored with `stability`) show how much a run's score moves between passes.
  This measures stability; it doesn't add games.
- **Probe Terra** for leakage, so its row stands on the same footing.
- **A local run:** Qwen3.5-4B on Apple Silicon through the `mlx` backend.

## Running it

Run these from the repository root. To score the saved picks, you only
need the install, `snapshot` and `report` steps. For new forecasts, choose
a backend below. Configure the `llm` CLI for the named model before using
the `llm` examples.

```bash
pip install -e '.[test]'
python -m forecaster snapshot            # download CSVs into forecaster/data/ and update MANIFEST.json
python -m forecaster baselines
python -m forecaster probe --backend llm --model gpt-oss-120b --out forecaster/results/fresh-probe.json
python -m forecaster run --backend llm --model gpt-oss-120b --condition alone --out forecaster/results/fresh-alone.jsonl
python -m forecaster run --backend mlx --model mlx-community/Qwen3.5-4B-4bit --condition with_elo
python -m forecaster report forecaster/results/*.jsonl --misses 5

# another season: same commands with --season (files go to results/season-<year>/)
python -m forecaster baselines --season 2025 --weeks 1-18
python -m forecaster probe --backend llm --model gpt-oss-120b --season 2025 --weeks 1-18
python -m forecaster run --backend llm --model gpt-oss-120b --condition with_elo --season 2025 --weeks 1-18
python -m forecaster report --season 2025 --weeks 1-18 forecaster/results/season-2025/*.jsonl

# live: games kicking off in the next 4 hours, then score what has finished
python -m forecaster live --backend llm --model gpt-oss-120b --condition with_elo --refresh --within 4
python -m forecaster report --weeks 15-18 --against forecaster/results/live/2026/baseline-elo.jsonl \
  forecaster/results/live/2026/*.jsonl

# repeated runs: five passes per game, then the spread and the averaged pick
python -m forecaster run --backend llm --model gpt-oss-120b --condition with_elo --repeats 5
python -m forecaster stability forecaster/results/llm_gpt-oss-120b-with_elo-r*.jsonl
```

`--repeats N` writes one file per pass (`-r1.jsonl` to `-rN.jsonl`), each of
which resumes on its own. `stability` scores each pass, gives the mean,
standard deviation and range of their points, then averages the usable
probabilities per game and compares that averaged pick with Elo using the
same bootstrap as `report`. A game with no usable answer in any pass still
scores as 50%. Passes only differ when the backend samples: the `openai`
backend asks for temperature 0 and `mlx` decodes greedily, so their passes
would come out the same or nearly so.

Backends: `llm` (the `llm` CLI), `mlx` (local on Apple Silicon, needs
`mlx-lm`), `openai` (any OpenAI-compatible server such as `mlx_lm.server`).
Runs are JSON Lines and resume where they stopped. The `--out` examples
give the probe and the `alone` run fresh files so the probe won't overwrite
the saved result and the run won't skip every game. The LLM runs above went
through the `llm` CLI (`--model gpt-oss-120b`, `--model gpt-6.1-terra`).

`report --weeks 1-6` and `--weeks 7-13` give the half-season splits, and
`report --json` includes each comparison's share of resamples ahead of Elo.
The size of each model's change from Elo's line was counted from the saved
picks in `results/`.

A fresh `snapshot` will record new hashes once nflverse adds later weeks,
but the scored weeks reproduce the numbers above exactly. The nflverse files
themselves stay off the repository; see [NOTICE.md](../NOTICE.md).
