# Attributions and third-party data

N4L (National Forecasting League) is a free-to-play pick'em game run privately
among friends and family. The source code is public; the running instance is
invite-only. It is **not affiliated with, endorsed by, or sponsored by** the
National Football League, any NFL club, FiveThirtyEight, ABC News, or ESPN.
"National Forecasting League" and "N4L" are not NFL marks.

## FiveThirtyEight

The `og/` directory is a vendored copy of FiveThirtyEight's public NFL
forecasting-game repository, used under the MIT License. Its copyright notice
is retained verbatim at [`og/LICENSE`](og/LICENSE) and must stay there.

    Copyright (c) 2021 ABC News Internet Ventures

Two distinct things come from 538, and they are worth separating:

- **Historical game data.** `og/data/nfl_games.csv` (NFL results back to 1920
  with 538's Elo win probabilities) is read directly by `elogim/backfill.py`.
  This is the part the MIT grant actually does work for.
- **The Elo model.** `elogim/elo.py` reimplements the rating update in 538's
  published code (`og/forecast.py`, covered by the same MIT grant), with
  home-field advantage and the reversion target tuned differently.
  `tests/test_elo_math.py` checks it against that file.

The 538 scoring rule used here (25 - 100 x (prob - outcome)^2) is their
published Brier-based formula.

## nflverse

Two nflverse repositories are used, on different terms.

### nfldata (schedules, results, betting lines)

`elogim/backfill.py` fetches 2021-2025 schedules and results from
[nflverse/nfldata](https://github.com/nflverse/nfldata).

**Licensing status: settled for this repository's purposes.** `nfldata` ships
no LICENSE file and its README states no terms (rechecked December 2026), so
there is no grant to rely on. None is needed here, for two reasons:

- **Nothing from `nfldata` is redistributed.** This repository contains no
  copy of its files. `backfill.py` downloads `games.csv` at run time, on the
  operator's machine, the same way any reader of that public URL would. The
  only third-party data committed here is 538's, under MIT (above).
- **What is used are facts.** Schedules, final scores and dates are facts,
  and facts are not copyrightable in the US (*Feist v. Rural*, 499 U.S. 340
  (1991)). The app takes those fields only; it does not reproduce `nfldata`'s
  selection or arrangement as a compilation.

nflverse is credited here and in `backfill.py` as a courtesy. If `nfldata`
ever adopts a license, follow its attribution terms. Do not start committing
a cached copy of `games.csv` without revisiting this section first.

### nflverse-data (injury reports)

The offline backtest in `forecaster/` uses the 2024 to 2026 injury reports from
[nflverse/nflverse-data](https://github.com/nflverse/nflverse-data), licensed
under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). They are
filtered to the columns and players the backtest needs and reformatted as text
in its prompts.

### What the backtest keeps

Neither source's files are committed. `python -m
forecaster snapshot` downloads `nfldata`'s `games.csv` and nflverse's 2024
to 2026 injury reports onto the operator's machine; `forecaster/data/*.csv` is
gitignored, and only a manifest of row counts and SHA-256 hashes is
committed. The committed `forecaster/results/` files hold win probabilities
and model replies keyed by game ID, not copies of either file. The live picks
in `forecaster/results/live/` also keep the exact prompt, which quotes the
game's facts (records, rest days and each team's listed injuries).

## ESPN

`elogim/espn.py` reads live schedules and scores from
`site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard`, an
undocumented public endpoint used without an API key. This is an informal
arrangement with no terms granting access; it may be rate-limited or withdrawn
at any time, and the app should degrade gracefully if it is.

## NFL trademarks

Team names and abbreviations appear here **nominatively** — to identify real
teams in a factual context, which is what nominative use covers.

Club logos are deliberately **not** used. Earlier versions hot-linked logo
images from ESPN's CDN; these were replaced with team-color crests bearing the
team abbreviation (`.team-crest` in `elogim/static/style.css`). That removed
two separate problems at once: display of club trademarks, and serving image
bandwidth off a third party's infrastructure. Please do not reintroduce logo
hot-linking.

## Scope

This app is free to play and invite-gated. There are no entry fees, prizes, or
payouts of any kind. Introducing any of those would move the project into
contest, sweepstakes, and gambling law — which varies state by state — and
would substantially change the trademark analysis above. Don't add them without
taking real advice first.
