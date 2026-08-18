# Follow-ups after the preseason + simplified-login branch

Filed 2026-08-18, when `preseason-and-magic-links` was completed. None of these
block that branch; each was found during its reviews and deliberately deferred.

## Correctness — worth doing before the 2026 postseason

### 1. `advance_week` still rolls the season over at an *unsynced* week 23
`elogim/data.py` guards `if week < SUPER_BOWL_WEEK`. Week 23 with **zero games**
passes both the incomplete-games check (trivially 0) and that guard, so the
destructive branch fires: the season increments and every team's Elo regresses a
third of the way to 1500. `do_sync`/`poll_scores` set `current_week = 23` as soon
as ESPN reports postseason week 5 — i.e. *during* Super Bowl week, before the game
is synced. Fix: also require at least one game in the current week before rolling
over.

### 2. Auto-sync bypasses mean reversion entirely
`elogim/app.py` and `elogim/tasks.py` write `current_season`/`current_week`
straight from ESPN without going through `advance_week`. If nobody clicks
"Advance" while on the final week, the year rolls over with **no** between-season
regression at all. Pre-existing. Pair this with item 1 — they are the same
rollover design problem and should be fixed together.

## A live wrong answer today, unrelated to this branch

### 3. Washington is missing from the historical Elo replay
`elogim/backfill.py`'s `HIST_TEAM_MAP` lacks `"WSH": "WAS"`, so Washington is
dropped from the 538 replay (31 of 32 teams) and enters the nflverse leg at a flat
1500. Its power ranking is therefore probably wrong right now.

## Smaller items

4. `snapshot_elo` is called by `/sync` but not `/sync-week`, so a regular week
   fetched with the new Fetch control gets no `elo_history` row. Harmless for
   preseason (ratings do not move), but it leaves gaps in the season.
5. `sync_week`/`sync_scores` keep a `season_type` parameter that is now derived
   internally and silently ignored. The only remaining caller passing it is a
   test. A dead parameter is the exact shape of the bug class this branch kept
   producing — delete it.
6. `list_players` has no `pin_hash IS NOT NULL` filter, so a user row without a
   code appears on the public roster picker as a name nobody can sign in as.
   Moot if the production `users` table is reset, but it will recur if
   `get_or_create_user` is ever reachable again.
7. No CSRF protection on any POST route, which now includes the admin
   `/players/*` actions. Blocked by the project's no-new-dependencies rule.
8. A locked-out or code-reset player keeps any session they already have —
   resetting someone's code does not evict their signed-in devices.
9. `week_title(1)` is `"Week 1 Matchups"`, so a regular week's empty state reads
   "No games scheduled for Week 1 Matchups." Correct but clunky; the preseason and
   playoff cases read well.
10. On PostgreSQL `ORDER BY kickoff` sorts NULLs last; on SQLite it sorts them
    first. Manually added games (no kickoff) therefore appear at the top locally
    and the bottom in production.
