# N4L forecaster: can an LLM beat Elo at N4L?

An offline backtest. Each 2026 regular-season game from weeks 1 to 13 gets a
fact sheet built only from what was public before kickoff, a language model
gives the home team's win probability, and the pick is scored with the same
538 Brier points the league uses. The baselines are the app's own Elo model
and the betting market.

Nothing here is imported by the web app or writes to its database.

## What a model sees

Teams, home or neutral site, rest days, division game, roof, each team's
record from **earlier weeks only**, and the final injury report for the week
(Out, Doubtful, Questionable). It never sees the score, the betting line,
weather readings or the actual starting quarterbacks: those are recorded
after the game, so the snapshot drops them. `tests/test_forecaster.py` checks
these guards.

Two conditions:

- `alone`: the fact sheet only.
- `with_elo`: the fact sheet plus Elo's probability, to adjust where the
  facts justify it.

A reply with no usable number scores as 50%, what a blank slider is worth,
so skipping hard games can't help a model.

## Leakage

A model trained on text from after these games would just remember the
results. `python -m forecaster probe` asks for the final scores of 20
sampled games with no context; a model that names winners far above chance
or hits exact scores is flagged and its backtest should be set aside.

## Results so far

192 scored games (one tie is not scored), weeks 1 to 13 of 2026. Every
run's picks are in `results/`, and `results/report.txt` has the full
report, with calibration tables and each forecaster's worst misses.

| Forecaster | 538 points | Brier | Log loss | Picked winner | vs Elo, 95% interval |
|---|---:|---:|---:|---:|---|
| gpt-oss-120b, given Elo's odds (`with_elo`) | 794.9 | 0.2086 | 0.6042 | 66.7% | +119.4 (-45.8 to +277.1) |
| Betting market (no-vig moneyline) | 731.4 | 0.2119 | 0.6124 | 67.2% | +56.0 (-179.9 to +299.1) |
| gpt-oss-120b, facts only (`alone`) | 702.9 | 0.2134 | 0.6159 | 65.6% | +27.5 (-319.4 to +380.6) |
| GPT-6.1 Terra, given Elo's odds (`with_elo`) | 699.3 | 0.2136 | 0.6147 | 66.1% | +23.8 (-93.8 to +149.9) |
| N4L Elo | 675.5 | 0.2148 | 0.6148 | 65.1% | |

What this does and doesn't show:

- **Given Elo's odds, both LLMs finished ahead of Elo**, gpt-oss by 119
  points and Terra by 24. Neither interval excludes zero, so 192 games are
  not enough to call either a real improvement.
- **On the facts alone, gpt-oss finished between Elo and the market**, 28
  points ahead of Elo with almost the same log loss, and an interval far
  wider than either gap. One of its 192 replies had no usable number and
  scored as 50%.
- **The market leads Elo by 56 points**, also inside the noise. Calibration
  says more: Elo's 60-70% favourites won only 49% of the time, while the
  market's buckets sit within a few points of what it said.
- **gpt-oss passed the leakage probe**: asked for 20 final scores with no
  context, it claimed none (0 right winners, 0 exact scores). Terra has
  not been probed yet, so its row should be read with that caveat.

The LLM runs went through the `llm` CLI (`--model gpt-oss-120b`,
`--model gpt-6.1-terra`), all on the snapshot whose hashes are in
`data/MANIFEST.json`. A local
Qwen3.5-4B run on Apple Silicon is next.

## Running it

```bash
pip install -e '.[test]'
python -m forecaster snapshot            # download nflverse files into data/ (not committed)
python -m forecaster baselines
python -m forecaster probe --backend llm --model gpt-oss-120b
python -m forecaster run --backend llm --model gpt-oss-120b --condition alone
python -m forecaster run --backend mlx --model mlx-community/Qwen3.5-4B-4bit --condition with_elo
python -m forecaster report results/*.jsonl --misses 5
```

Backends: `llm` (the `llm` CLI), `mlx` (local on Apple Silicon, needs
`mlx-lm`), `openai` (any OpenAI-compatible server such as `mlx_lm.server`).
Runs are JSON Lines and resume where they stopped.

`data/MANIFEST.json` records the SHA-256 of each downloaded file, and every
run copies those hashes into its header, so a result names the snapshot it
used. The nflverse files themselves stay off the repository; see
[NOTICE.md](../NOTICE.md).
