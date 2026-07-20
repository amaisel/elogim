# Attributions and third-party data

N4L (National Forecasting League) is a private, free-to-play pick'em game run
among friends. It is **not affiliated with, endorsed by, or sponsored by** the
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
- **The Elo model.** `elogim/elo.py` and `elogim/models.py` are an independent
  reimplementation of 538's published methodology, not a copy of their source.
  Algorithms are not copyrightable in any case.

The 538 scoring rule used here (25 - 100 x (prob - outcome)^2) is their
published Brier-based formula.

## nflverse

`elogim/backfill.py` fetches 2021-2025 schedules and results from
[nflverse/nfldata](https://github.com/nflverse/nfldata).

**Licensing status: unresolved.** That repository ships no LICENSE file at its
root, and its README states no terms. Related nflverse projects are permissive
(nflfastR is MIT), and nflverse data releases have generally been offered under
CC BY 4.0, but neither of those governs `nfldata` itself. We attribute in good
faith and treat the contents as facts rather than as licensed material.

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
