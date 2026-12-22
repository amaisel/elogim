#!/usr/bin/env bash
# Hourly live picks for the forecaster study (forecaster/live.py).
#
# Run from cron on a machine with the `llm` CLI configured, in a checkout of
# this repo kept on the forecaster-picks branch, never main (main deploys the
# app). Each run refreshes the nflverse snapshot, asks every model about games
# kicking off in the next 4 hours, then commits and pushes the new picks. The
# pushed commit is the public timestamp that the picks came before kickoff.
#
#   7 * * * * cd ~/git/elogim-picks && scripts/forecaster_live.sh >> ~/forecaster-live.log 2>&1
#
# MODELS lists backend:model:condition triples; override it in the cron line.
set -euo pipefail

exec 9>"$(git rev-parse --git-dir)/forecaster-live.lock"
flock -n 9 || { echo "another live run is still going"; exit 0; }

git checkout -q -- forecaster/data/MANIFEST.json  # each run re-freezes it; only picks are committed

MODELS="${MODELS:-llm:gpt-oss-120b:with_elo llm:gpt-oss-120b:with_market llm:gpt-oss-120b:alone llm:gpt-6.1-terra:with_elo}"
BRANCH="${BRANCH:-forecaster-picks}"
PY="${PY:-python}"

git fetch -q origin "$BRANCH"
git checkout -q "$BRANCH"
git merge -q --ff-only "origin/$BRANCH"

"$PY" -m forecaster snapshot --seasons 2026
for spec in $MODELS; do
  IFS=: read -r backend model condition <<<"$spec"
  "$PY" -m forecaster live --backend "$backend" --model "$model" --condition "$condition" \
    --within 4 --margin 20 || echo "live run failed: $spec"
done

if [ -n "$(git status --porcelain forecaster/results/live)" ]; then
  git add forecaster/results/live
  git commit -q -m "forecaster: live picks $(date -u +%Y-%m-%dT%H:%MZ)"
fi
# Checked separately, so a push that failed last hour is retried even with no new picks.
if [ -n "$(git rev-list "origin/$BRANCH..HEAD")" ]; then
  git push -q origin "$BRANCH"
fi
