# Can an LLM beat Elo at N4L?

N4L scores every NFL pick with FiveThirtyEight's Brier points, and the app
ships its own Elo model as the line to beat. This folder asks a narrow
question: if a language model gets the same pre-game facts a fan would have,
does it forecast better than that Elo model, and better than the betting
market?

It is an offline backtest. Nothing here is imported by the web app or writes
to its database.

## Short answer

- **Given Elo's odds as a starting point, gpt-oss-120b came out slightly
  ahead of Elo, but not by enough to call it better.** Its first pass scored
  795 points to Elo's 676, but it was the best of six. Five fresh passes
  averaged 706 (range 622 to 770). Averaging their five answers per game
  scored 722, 47 points ahead of Elo, with a 95% interval of -104 to +200,
  so the true gap could be zero or below.
- **On the facts alone, no model reliably beat Elo.** gpt-oss's five fresh
  passes averaged 648 points, below Elo's 676 (averaging their answers per
  game gave 685, 9 ahead), and GPT-6 Luna scored 555.
- **Nothing here is statistically significant at 192 games.** If the
  averaged gpt-oss gap is real and stays this size, about 2,200 games would
  bring it level with the 95% bar, with only an even chance of clearing it,
  and about 4,500 would give an 80% chance. A fair test can only use games
  played after a model's training cutoff (mid-2024 for gpt-oss), and there
  are about 820 such regular-season games once this season ends.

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
| GPT-6 Luna, given Elo's odds (`with_elo`) | 677.0 | 0.2147 | 0.6178 | 66.1% | +1.6 (-150.8 to +159.5) | 51% |
| N4L Elo | 675.5 | 0.2148 | 0.6148 | 65.1% | | |
| GPT-6 Luna, facts only (`alone`) | 554.7 | 0.2211 | 0.6349 | 67.2% | -120.8 (-428.0 to +196.0) | 23% |

192 scored games, one pass per row (the gpt-oss rows are its first pass).
One of gpt-oss's `alone` replies had no usable number and scored as 50%.
Every run's picks are in `results/`. `results/report.txt` and
`results/report-gpt-6-luna.txt` have the full reports, with calibration
tables and each forecaster's worst misses.

### Repeated runs

Each pick above is one sample from the model, so a lucky or unlucky draw
moves a run's score. gpt-oss was asked every game five more times per
condition (`run --repeats 5`). `results/stability-gpt-oss-120b-repeats.txt`
has the output.

| gpt-oss-120b, five fresh passes | Each pass | Mean (sd) | Five answers averaged per game | vs Elo, 95% interval | Ahead of Elo in resamples |
|---|---|---:|---:|---|---:|
| Given Elo's odds (`with_elo`) | 622, 720, 770, 701, 716 | 706 (54) | 722.0 | +46.5 (-103.9 to +200.0) | 72% |
| Facts only (`alone`) | 578, 731, 708, 685, 538 | 648 (85) | 684.9 | +9.4 (-323.4 to +347.1) | 53% |

- **The first `with_elo` pass was a high draw.** At 795 it scored above all
  five fresh passes. Four of the five still beat Elo, by 25 to 94 points, and
  one trailed it by 54.
- **The facts-only passes swing more.** They ranged over 193 points, and
  two of the five finished below Elo.
- **Averaging helps a little.** The averaged answer beat the mean single
  pass in both conditions, which a squared-error score like this one
  guarantees, but it didn't change the picture.

Repeats measure the model's stability. They don't add games, so they can't
fix the sample-size limit.

### How sure we are

Not very. Every interval in the table includes zero, so none of these
forecasters is shown to be better than Elo, and the market isn't either.
The ordering is a result to retest, not a ranking.

A few things point the same way, which is why the `with_elo` result is worth
following up:

- **gpt-oss with Elo is the most consistent lead.** Its first pass led Elo in both
  halves of the sample (+30 in weeks 1 to 6, +89 in weeks 7 to 13), four of
  five fresh passes beat Elo, and its interval is much narrower than the
  `alone` runs', because it mostly makes small changes to a decent line
  rather than starting from scratch.
- **The `alone` result is not stable.** gpt-oss's first facts-only pass led
  Elo by 114 points in weeks 1 to 6 and trailed it by 86 in weeks 7 to 13,
  and its fresh passes ranged from 138 points behind Elo to 56 ahead. One
  guess, not tested: Elo's early lines lean on last season's ratings, and
  the injury report helps most while those are stale.
- **Sample size is the binding limit.** The per-game point differences
  between the averaged gpt-oss `with_elo` picks and Elo have a mean of 0.24
  and a standard deviation of 5.8. At that size, about 2,200 games would put
  the gap at the usual 95% bar, with only an even chance of clearing it,
  and about 4,500 would give an 80% chance of clearing it. Older
  seasons can't simply be added: games before mid-2024 could be in
  gpt-oss's training data, so the clean pool is the 2024 to 2026 seasons,
  about 820 regular-season games once this season ends.

### What the models did with Elo's number

The `with_elo` runs behaved differently.

- **Terra mostly kept Elo's line.** Its median change was about 2
  percentage points, and it moved 5 percentage points or more on 33 of 192
  games.
- **gpt-oss adjusted more.** Its median change was about 5 percentage
  points, and it moved 5 or more on 89 games. Head to head, gpt-oss's first
  pass beat Terra by 96 points (95% interval -15 to +207), but its five-pass
  average led Terra by only 23 (-62 to +109), so this is not a settled
  difference either.
- **Luna sat in between.** Its median change was about 3 percentage points,
  and it moved 5 or more on 50 games. It finished level with Elo (+1.6).

### Calibration and misses

- **Elo's 60 to 70% picks came in low.** Teams Elo gave a 60 to 70% chance won
  only 49% of the time (69 games, 95% interval about 38 to 61%). That is one
  of five buckets, and the buckets on either side ran the other way, so it
  is worth watching rather than a settled flaw. The market's buckets, and
  gpt-oss's `with_elo` buckets, sit within a few points of what they said
  for most ranges.
- **The worst LLM misses share a pattern.** All five single-pass LLM runs
  in the table have the same two games among their five worst picks:
  Seattle at Washington and Buffalo at New England, where the model marked
  down a team missing its starting quarterback and that team won. Elo also
  missed Seattle at Washington, so not all of that is the injury reasoning.
  Five misses per run are an anecdote, not a finding, but they suggest
  where the injury reasoning overreaches.

## Limits

- **192 games**, one season, weeks 1 to 13. See above.
- **Three LLMs, one prompt.** Results could move with the prompt wording or
  the sampling settings. Only gpt-oss was repeated, so Terra's and Luna's
  rows are single draws.
- **Terra and Luna haven't been through the leakage probe yet**, so their
  rows should be read with that caveat.
- **The fact sheet is thin on purpose.** It has records and injuries but no
  stats, depth charts or news. A model's own background knowledge of rosters
  and coaches is older than the season (gpt-oss's stops in mid-2024).
- **The market baseline is whatever line nflverse recorded** for each game.
  It is a strong reference, but its timing relative to the injury report
  isn't controlled here.
- **Elo here is the app's model**, 538's classic Elo with no quarterback
  adjustment, unlike 538's later version. Beating it is a lower bar than
  beating 538's full model.

## What's next

- **Probe Terra and Luna** for leakage, so their rows stand on the same footing.
- **Rerun at season's end.** Weeks 14 to 18 add about 80 games, which still
  won't settle the question on its own but narrows the intervals.
- **Backtest 2024 and 2025.** Both seasons are after gpt-oss's cutoff, and
  nflverse has their games, moneylines and injury reports, so they add about
  540 clean games (the code currently fixes the season at 2026). With all
  three seasons the test reaches about 820 games, still short of the 2,200
  to 4,500 above. That would make the interval about half as wide, which
  tightens it rather than settles it. That works for gpt-oss. Terra and Luna can
  use those seasons only if their published cutoffs are also before
  September 2024, and the probe should still be run.
- **A local run:** Qwen3.5-4B on Apple Silicon through the `mlx` backend, to
  see whether a small local model can do any of this.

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
through the `llm` CLI (`--model gpt-oss-120b`, `--model gpt-6.1-terra`,
`--model gpt-6-luna`).

`report --weeks 1-6` and `--weeks 7-13` give the half-season splits, and
`report --json` includes each comparison's share of resamples ahead of Elo.
The size of each model's change from Elo's line was counted from the saved
picks in `results/`.

A fresh `snapshot` will record new hashes once nflverse adds later weeks,
but the scored weeks reproduce the numbers above exactly. The nflverse files
themselves stay off the repository; see [NOTICE.md](../NOTICE.md).
