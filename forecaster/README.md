# Can an LLM beat Elo at N4L?

N4L scores every NFL pick with FiveThirtyEight's Brier points, and the app
ships its own Elo model as the line to beat. This folder asks a narrow
question: if a language model gets the same pre-game facts a fan would have,
does it forecast better than that Elo model, and better than the betting
market?

It is an offline backtest. Nothing here is imported by the web app or writes
to its database.

## Short answer

Over 750 regular-season games, 2024 through week 14 of 2026, one pass
per game ([season by season](#more-games-and-picks-made-before-kickoff)):

- **Given Elo's odds as a starting point, gpt-oss-120b came out ahead of
  Elo, but not by enough to call it better.** It scored 2,810 points to
  Elo's 2,588, a lead of 222 with a 95% interval of -112 to +555, so the
  true gap could be zero or below.
- **That lead leans on one high draw.** For 2026 weeks 1 to 13 it uses
  the first pass, the best of six. Averaging the five fresh passes' answers
  for each of those games instead cuts the lead to 150 (-173 to +483). The
  other games have one pass each, so luck there is unmeasured.
- **On the facts alone, gpt-oss didn't beat Elo.** It finished 101 points
  behind (-745 to +544).
- **The betting market did beat Elo**, by 641 points (+160 to +1,135).

Most of the detailed tests below, with three models and repeated passes, use the
first 192 scored games of 2026. None of the LLM runs there is significantly
better than Elo either.

Settling it would take thousands of games. If the 750-game lead is real and
stays the same size per game, about 1,800 games would bring it level with
the 95% bar, with only an even chance of clearing it, and about 3,700 would
give an 80% chance. With the averaged 2026 answers those become about 3,800
and 7,800. A fair test can only use games played after a
model's training cutoff (mid-2024 for gpt-oss), and there are about 820 such
regular-season games once this season ends.

## How the backtest works

**Games.** The main results table uses every 2026 regular-season game from
weeks 1 to 13: 193 games, of which 192 are scored (ties aren't scored, as in
the app). The 750-game totals add the 2024 and 2025 seasons and week 14 of
2026 ([below](#more-games-and-picks-made-before-kickoff)).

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
hard games. Explicit percentages are interpreted as percentages, even below
1%; booleans, malformed numeric tokens and invalid JSON probability fields
are not usable forecasts. The 1% to 99% clipping rule is unchanged.

**Scoring.** Each pick earns the league's own points, `25 - 100 * (p - outcome)^2`:
up to +25 for a confident right pick, down to -75 for a confident wrong one,
and 0 for a coin flip. The report also gives the plain Brier score, log
loss, winner-pick accuracy, and a calibration table. The historical
"Picked winner" column divides correct directional picks by all scored games,
including neutral (exactly 50%) and missing picks in the denominator.
New reports also show directional coverage and accuracy conditional on a
directional pick; a missing or neutral pick is not a selected winner.
The legacy favourite calibration uses the home team as its reference at
exactly 50%; directional coverage is reported separately.

**Baselines.**

- **N4L Elo:** the app's own rating engine (`elogim/elo.py`), replayed from
  538's history through the snapshot in kickoff order, so each game's line
  uses only results that finished before it.
- **Betting market:** the moneylines nflverse records for each game, turned
  into a probability with the bookmaker's margin removed.

**Uncertainty.** Each comparison with Elo is paired by game: take the
per-game point difference, resample the games with replacement 2,000
times, and read off the middle 95% of the totals. New reports retain that
interval and also resample whole season-weeks as a sensitivity check:
sum the paired differences within each season-week, then draw the same
number of week blocks with replacement. This keeps within-week dependence
intact and allows the number of games in a draw to vary. It does not capture
cross-week dependence (including repeated teams), and intervals based on few
weeks are unstable. The historical tables below use game resampling.

For the 750 scored games in 50 season weeks, the week intervals for point
differences against Elo are −91.7 to +521.2 for the model given Elo,
−764.5 to +540.1 for facts alone, and +142.0 to +1,181.0 for the market.
Replacing the first pass with the five pass average for 2026 weeks 1 to 13
gives −151.3 to +440.2 for the model given Elo. Only the market interval
excludes zero. These checks use the saved predictions and the games.csv
hash in data/MANIFEST.json, reconstructed with the snapshot column filter
from [nflverse history](https://github.com/nflverse/nfldata/commit/cba7ef9fc30e80cfaf9d7cce5539910db63506c5).
They verify scoring. They cannot establish what the models knew at prediction time.

## Keeping it honest

A backtest on a finished season is only fair if the model can't see, or
remember, how the games went.

- **Post-game facts are kept out of the prompts, with one known miss.** A
  game's score never reaches its own prompt, and the snapshot drops the
  weather readings, the actual starting quarterbacks and the referee. Records
  count weeks before the game's week, so a
  Thursday result never reaches a Sunday prompt. The betting line is also
  kept out, so the market stays a separate benchmark.
  `tests/test_forecaster.py` checks these guards.
- **The miss is one injury line in one of the 750 games.** Baltimore at
  Kansas City, week 1 of 2024, lists Kyle Van Noy as out, a row nflverse
  last changed about three hours after kickoff. Without that game, gpt-oss
  given Elo's odds leads Elo by 220 points (-118 to +577) instead of 222, and
  on the facts alone trails by 108 (-774 to +548) instead of 101.
- **Elo can't peek either.** A test checks that the replay sets each game's
  line before that game's result moves the ratings.
- **Memory is tested directly.** `python -m forecaster probe` asks a model
  for the final scores of 20 sampled games with no context. gpt-oss-120b
  claimed none of them (0 right winners, 0 exact scores). Its published
  knowledge cutoff is June 2024, well before this season.
- **Every result names its data.** `data/MANIFEST.json` holds the SHA-256 of
  each downloaded file, and every model run copies those hashes into its header.
  One exception: week 14 of 2026 was added to the gpt-oss `alone` and
  `with_elo` runs and the Terra run from a later snapshot, so those files'
  headers cover weeks 1 to 13 only.

## Results

| Forecaster | 538 points | Brier | Log loss | Picked winner | vs Elo, 95% interval | Ahead of Elo in resamples |
|---|---:|---:|---:|---:|---|---:|
| gpt-oss-120b, given Elo's odds (`with_elo`) | 794.9 | 0.2086 | 0.6042 | 66.7% | +119.4 (-45.8 to +277.1) | 93% |
| Betting market (no-vig moneyline) | 731.4 | 0.2119 | 0.6124 | 67.2% | +56.0 (-179.9 to +299.1) | 68% |
| gpt-oss-120b, facts only (`alone`) | 702.9 | 0.2134 | 0.6159 | 65.6% | +27.5 (-319.4 to +380.6) | 57% |
| GPT-6.1 Terra, given Elo's odds (`with_elo`) † | 699.3 | 0.2136 | 0.6147 | 66.1% | +23.8 (-93.8 to +149.9) | 64% |
| GPT-6 Luna, given Elo's odds (`with_elo`) † | 677.0 | 0.2147 | 0.6178 | 66.1% | +1.6 (-150.8 to +159.5) | 51% |
| N4L Elo | 675.5 | 0.2148 | 0.6148 | 65.1% | | |
| GPT-6 Luna, facts only (`alone`) † | 554.7 | 0.2211 | 0.6349 | 67.2% | -120.8 (-428.0 to +196.0) | 23% |

† Not yet probed for leakage. Terra was released on
[October 26, 2026](https://vals.ai/models/openai_gpt-6.1-terra), after
105 of these 192 games had been played.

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

Not very, on these 192 games. Every interval in the tables above includes
zero, so none of these forecasters is shown to be better than Elo here, and
the market isn't either. Over all 750 games the market is, and gpt-oss still
isn't ([below](#more-games-and-picks-made-before-kickoff)).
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

- **192 games** in the main table, from one season, weeks 1 to 13. The added
  seasons below cover gpt-oss only, with one pass each.
- **Three LLMs, and one prompt per condition.** Results could move with the prompt wording or
  the sampling settings. Only gpt-oss was repeated, so Terra's and Luna's
  rows are single draws.
- **Terra and Luna haven't been through the leakage probe yet**, so their
  rows should be read with that caveat.
- **Injury report timing can't be checked for 2025 and 2026.** nflverse's
  2024 file says when each row last changed, which is how the late line above
  was found. The later files don't.
- **Some roof facts are from game day.** At the five stadiums with
  retractable roofs, nflverse fills in open or closed later; 116 of the 750
  fact sheets have it. Live prompts leave it out when it isn't known yet.
- **The fact sheet is thin on purpose.** In the main table it has records and
  injuries but no stats, depth charts or news. A model's own background knowledge of rosters
  and coaches is older than the season (gpt-oss's stops in mid-2024).
- **The market baseline is whatever line nflverse recorded** for each game.
  It is a strong reference, but its timing relative to the injury report
  isn't controlled here.
- **Elo here is the app's model**, 538's classic Elo with no quarterback
  adjustment, unlike 538's later version. Beating it is a lower bar than
  beating 538's full model.

## More games, and picks made before kickoff

The main table can't settle the question at 192 games, so this phase adds
games in two ways.

**Two more seasons.** The 2024 and 2025 regular seasons both start after
gpt-oss-120b's June 2024 knowledge cutoff, and it claimed none of the 20
sampled scores in either season's memory probe. It was asked the same fact
sheets once per game, and week 14 of 2026 was added:

| Season | Scored games | Elo | gpt-oss, given Elo's odds, vs Elo | gpt-oss, facts only, vs Elo | Market vs Elo |
|---|---:|---:|---|---|---|
| 2024, weeks 1-18 | 272 | 1,090.2 | +19.1 (-166.4 to +212.6) | +28.4 (-277.5 to +330.0) | +265.4 (-40.1 to +597.3) |
| 2025, weeks 1-18 | 271 | 713.2 | +71.0 (-155.1 to +300.6) | -167.7 (-616.4 to +262.7) | +312.8 (+52.0 to +558.9) |
| 2026, weeks 1-14 | 207 | 784.5 | +132.4 (-36.9 to +300.1) | +38.3 (-317.9 to +406.4) | +62.6 (-172.0 to +309.4) |
| All three | 750 | 2,587.9 | +222.4 (-112.0 to +555.5) | -101.0 (-744.6 to +543.9) | +640.8 (+159.7 to +1,134.7) |

- **Given Elo's odds, gpt-oss is still not shown to beat Elo.** The pooled
  lead includes zero, and it leans on 2026's first pass, the high draw
  described above. Swapping in the five-pass average for weeks 1 to 13 cuts
  it to +149.5 (-173.4 to +482.9).
- **The market does beat Elo over three seasons.** That makes it the harder
  bar. gpt-oss given Elo's odds finished 418 points behind it (-904.7 to
  +81.4), so its 2026 lead over the market looks like a weak year for the
  market rather than an edge.

**What each piece of information is worth.** Four conditions give the model
one more thing on the same fact sheet, so comparing two runs on the same
games measures that one thing. One gpt-oss pass each, 2026 weeks 1 to 14:

| Condition | Adds to the fact sheet | 538 points | vs Elo, 95% interval |
|---|---|---:|---|
| `with_market` | the no-vig market probability | 846.5 | +61.9 (-235.1 to +353.7) |
| `with_elo_market` | Elo and the market | 832.0 | +47.5 (-187.9 to +274.2) |
| `stats_with_elo` | points for and against per game, last three results, and Elo | 787.0 | +2.5 (-195.1 to +201.9) |
| `stats` | the same stats without Elo | 450.1 | -334.4 (-730.7 to +67.3) |

On the same games the market itself scored 847.1, so given the line the
model did no better than the line. These are single passes, and the repeated
runs above show passes of one condition ranging over 150 points or more, so
only large gaps mean much. `alone` and `with_elo` are unchanged (a test pins
their exact text), so the saved runs stay comparable. The stats only count
earlier weeks. For the market conditions, the backtest's line is the one
nflverse recorded, which may come after the injury report; live picks use
the line at the moment of the pick.

**Live picks.** Starting with the Saturday games of 2026 week 15, `python -m forecaster live` asks a
model only about games that haven't kicked off and keeps, with each pick, the
time it was made, the kickoff time, the exact prompt, the snapshot hashes, and
Elo's and the market's numbers at that moment. A pick made before the game
can't come from memory, whatever the model's training date, and the market
line is timed like the pick. A game already picked is never asked again.
Picks go to `results/live/2026/`, one file per model and condition, and
`report` scores them like a backtest run, on only the games that were asked.
`scripts/forecaster_live.sh` runs this hourly from cron and pushes each batch to the
[`forecaster-picks`](https://github.com/amaisel/elogim/tree/forecaster-picks/forecaster/results/live/2026)
branch, so picks have a public timestamp before kickoff.

**Still to do:**

- **Score the live picks** at season's end. Weeks 15 to 18 add about 60
  games, which narrows the intervals but won't settle the question: all three
  seasons come to about 820 games, short of the thousands estimated above.
- **Probe Terra and Luna** for leakage, so their rows stand on the same
  footing. They can use the 2024 and 2025 seasons only if their published
  cutoffs are also before September 2024.
- **A local run:** Qwen3.5-4B on Apple Silicon through the `mlx` backend, to
  see whether a small local model can do any of this.

## Running it

Run these from the repository root. To score the saved picks, you only
need the install and `frozen-report` steps for the 750-game comparisons.
The report verifies the filtered games CSV against the published snapshot
hash and prints the pooled scores and both bootstrap intervals as JSON. It
uses the saved predictions, including the five-pass replacement for 2026
weeks 1 to 13. The exact 2026 injury snapshot is still needed to recreate
those prompts. For new forecasts, choose a backend below. Configure the
`llm` CLI for the named model before using the `llm` examples.

```bash
pip install -e '.[test]'
python -m forecaster frozen-report       # fetch the pinned games CSV and score the saved runs
# For a local copy, use frozen-report --games-source /path/to/games.csv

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
through the `llm` CLI (`--model gpt-oss-120b`, `--model gpt-6.1-terra`,
`--model gpt-6-luna`).

`report --weeks 1-6` and `--weeks 7-13` give the half-season splits, and
`report --json` includes each comparison's share of resamples ahead of Elo.
`report` takes one season at a time. `frozen-report` pools the three seasons'
saved picks in kickoff order through `bootstrap_vs` in `score.py`. It reads the
published Elo and market picks from `results/frozen-baselines/`, so regenerating
baselines for a season leaves those inputs intact.
The size of each model's change from Elo's line was counted from the saved
picks in `results/`.

A fresh `snapshot` records new hashes when nflverse updates its data.
`frozen-report` uses a temporary copy of the pinned games file, leaving the
active snapshot untouched. The [data attributions](../NOTICE.md) describe
how the nflverse files are used.
