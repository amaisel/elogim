# Follow-ups after the preseason + simplified-login branch

Filed 2026-08-18 from that branch's reviews. **All ten are now addressed** on
`elo-rollover-and-followups`; item 7 is mitigated rather than fully solved, and
says so below.

## Resolved

### 1 + 2. Between-season Elo reversion (`dbb790d`)
Reversion lived only inside `advance_week`'s rollover, which made it both
trigger-happy and skippable:

* **Fired when it should not have.** An unsynced week 23 rolled the season over —
  the "no incomplete games" check passes trivially when the week has *no* games —
  so pressing Advance during Super Bowl week, before the game synced, regressed
  all 32 teams. `advance_week` now also requires a completed game in the current
  week.
* **Skipped when it should not have been.** The ESPN sync paths wrote
  `current_season` directly, bypassing `advance_week`, so a year could roll over
  with no reversion at all. Both now go through `set_current_season_week`.

`apply_season_reversion` records the season it ran for and no-ops on an equal or
later marker, so reversion happens exactly once regardless of which route reaches
the new season first. `init_db` marks existing databases as already reverted for
their current season — verified against a branch of production, where the marker
lands on 2026 and ratings are untouched, so deploying cannot regress a
backfilled database a second time.

### 3. Washington was missing from the historical Elo replay (`51b1705`)
The 538 CSV uses `WSH`; `HIST_TEAM_MAP` had no entry, so the
`mapped in NFL_TEAMS` filter silently dropped the franchise and it entered the
nflverse leg at a flat 1500 instead of its replayed **1427** — a ~73-point
overstatement compounded across five seasons. A test now asserts every current
franchise survives the replay.

### 4, 5, 6, 9, 10. Smaller items (`387253e`)
* `/sync-week` now snapshots Elo as `/sync` already did.
* The ignored `season_type` parameter is gone from `sync_week`/`sync_scores` — a
  silently ignored argument is the shape of the bug that bit this branch twice.
* `list_players` reports `has_code`; the sign-in picker hides code-less rows
  instead of offering a name nobody can sign in as, and the admin panel flags
  them so they can be fixed.
* `week_name` gives prose ("No games scheduled for Week 5.") separate from the
  heading form ("Week 5 Matchups").
* `ORDER BY kickoff IS NULL, kickoff, id` puts kickoff-less games last on both
  engines; the bare form sorted them first on SQLite and last on PostgreSQL.

### 8. Resetting a code now evicts that player's devices (`7df7afd`)
A year-long session cookie meant resetting someone's code did nothing to the
devices already signed in as them. `users.session_epoch` is incremented by
`set_user_code`, and `before_request` treats a stale epoch as signed out. A
missing epoch reads as 0, so sessions predating the change survive the deploy
rather than signing the whole family out at once.

## Mitigated, not solved

### 7. CSRF
There are still no per-form CSRF tokens — that needs a dependency the project
does not budget for. What landed instead is cookie hardening: `SameSite=Lax` so
the session cookie cannot ride along on a cross-site request (which is the
attack), `HttpOnly` explicitly, and `Secure` on any non-local deploy.

That closes the realistic path. If the app ever grows beyond family use, real
tokens on the state-changing admin routes are the proper fix.
