# Preseason live test + simplified login

**Date:** 2026-08-17
**Status:** Approved design, not yet implemented

## Goal

Run a live family test of N4L during the 2026 NFL preseason, and remove the login
friction that would sink that test.

Two remaining preseason slates are available:

| Slate | ESPN week | Internal week | Kickoffs |
|---|---|---|---|
| Preseason 3 | 3 | −2 | Thu Aug 20 – Sat Aug 22 |
| Preseason 4 | 4 | −1 | Thu Aug 27 – Fri Aug 28 |

Preseason weeks 1 (Hall of Fame, Aug 7) and 2 (Aug 13) are already final and will
sync as completed history. **The first pickable slate kicks off Aug 20**, which is
the deadline for this work.

## Part 1 — Preseason support

### Week numbering

ESPN exposes preseason as `seasontype=1`, weeks 1–4, where week 1 is the Hall of
Fame game and 2–4 are the three preseason rounds (verified against the live API on
2026-08-17). Map these to **negative internal weeks**:

```
internal_week = espn_week - 5     # HOF -4, Pre 1 -3, Pre 2 -2, Pre 3 -1
```

Negative weeks sort before Week 1 under the existing `ORDER BY week`, cannot collide
with the 1–23 range, and need no schema change. Week 0 is intentionally never used.

Display: `PRE 1`–`PRE 3` in the week nav, `HOF` for −4. The section title in
`index.html` gains matching cases.

### Sync

Three call sites currently discard preseason. All three take the same mapping:

- `app.py::_sync_if_stale` — today returns early when `espn_st == 1`
- `app.py::do_sync` — today rewrites preseason into "week 1, regular"
- `tasks.py::poll_scores` — today returns early when `espn_st == 1`

`espn.py::sync_week` converts internal → ESPN week; it gains the inverse mapping for
`season_type == 1`.

### Elo isolation

Preseason results must never move team Elo — starters barely play, so the results are
noise, and the 2026 regular season must start from the backfilled ratings.

`games.season_type` already exists and `sync_week` already writes it, so no new column
is needed. Add a `season_type != 1` guard to the three places that mutate `teams.elo`:

- `app.py::_update_elo_for_completed`
- `tasks.py::_update_elo_for_week`
- `data.py::enter_score` (manual admin score entry)

`snapshot_elo` may run during preseason; it will simply record flat ratings.

### Scoring split

Preseason games carry the same `season` value (2026) as the regular season, so **every
query that scopes by season alone will absorb them**. An audit on 2026-08-17 found three:

- `data.py::get_scoreboard` (line 490)
- `data.py::get_leaderboard` (line 527)
- `models.py::get_model_accuracy` (line 192) — renders the models' season record at
  `index.html:50-57`; `_store_model_predictions` runs on every synced week, so preseason
  games do get predictions written and would otherwise pollute the model's displayed score

All three take a `phase` argument filtering on `games.season_type`: `= 1` for the
preseason board, `>= 2` for the regular board. The page renders whichever phase the
displayed week belongs to, labelled so it is clear preseason points do not carry into
the season.

Verified as not needing changes: `backfill.py` replays nflverse 2021–2025 and never reads
the `games` table; `snapshot_elo` writes `elo_history` rows at negative weeks, but nothing
reads that table; `get_available_seasons` listing 2026 off preseason games is intended.

## Part 2 — Simplified login

Replaces name + PIN + invite code with **one shared link and a 4-digit code**. The
existing hashed-PIN mechanism is kept; what goes away is the invite-code field, the
free-text name entry, and self-signup.

### One link

The shared link is just the app URL. `ELOGIM_INVITE_CODE` and the invite-code form
field are removed — the 4-digit code is the only gate.

### Login flow

Signed-out visitors get a login page that lists **existing players as tappable name
buttons** (no free-text name field), followed by a 4-digit code input using
`inputmode="numeric"` and `maxlength="4"` so phones show the number pad.

`POST /login` takes the selected name and the code. Unknown names are rejected —
`get_or_create_user` is no longer called from the login path, so **nobody can typo
themselves into a phantom account**. On success the session is set permanent with
`PERMANENT_SESSION_LIFETIME` = 365 days, so a device stays signed in.

### Code storage

`pin_hash` and werkzeug hashing are kept as-is. The only change to `set_user_pin` is
the validation rule: exactly 4 digits (`^\d{4}$`) instead of the current 4–64 characters.

Codes are hashed, therefore **not viewable** — including by the admin. A forgotten code
is resolved by re-setting it from the Players panel and telling the person, not by
looking it up. Nothing readable ever sits in the database or in a Neon backup.

### Brute-force throttling

A 4-digit code on a public URL is only 10,000 combinations, so `users` gains
`failed_attempts INTEGER NOT NULL DEFAULT 0` and `locked_until TEXT`.

- A wrong code increments `failed_attempts`.
- At 10 failures the name is locked for 15 minutes; login refuses with a "too many
  tries" message rather than checking the code.
- A successful sign-in resets the counter.
- The admin panel has an Unlock button to clear a lockout immediately.

### Admin "Players" panel

On the main page, gated by the existing `g.is_admin`:

- **Add player** — name + 4-digit code, creates the account
- **Roster list** — per player: a "Set code" box (for resets) and an Unlock button

Player creation happens only here. `/reset-pin` is replaced by a set-code route.

### Second device

No friction: the link is the same for everyone, so signing in on a laptop is "open the
site, tap your name, type four digits." This is why per-person magic links, QR codes,
and device pairing codes are all unnecessary — an earlier draft of this design carried
them to solve a problem this approach does not have.

### Accepted risk

Any family member who knows another's 4-digit code can sign in as them. Throttling stops
outsiders walking the code space; it does not stop someone who watched you type. For a
family pick'em that is the right trade.

## Part 3 — `advance_week` correctness

`data.py::advance_week` decides the season is over when `week + 1` has no games, then
rolls to `season + 1` and regresses every team's Elo a third of the way to 1500.
"No games next week" actually means "ESPN has not been synced that far yet," so this
fires wrongly in three places:

1. **Preseason gap** — week 0 is never populated, so advancing out of Pre 3 always trips it.
2. **Pro Bowl gap (live bug today)** — ESPN postseason week 4 is the Pro Bowl, and
   `espn.py` filters out the `AFC`/`NFC` pseudo-teams, so internal week 22 always syncs
   zero games. Advancing after the Conference Championships regresses every Elo
   *before the Super Bowl is played*.
3. **Unsynced mid-season week** — finishing Week 5 and advancing before Week 6 is synced
   does the same thing.

The season pointer self-heals (the next sync overwrites `current_season` from ESPN), but
the Elo regression is a destructive write that compounds on repeat. Recovery requires
re-running `python -m elogim.backfill`.

**Fix, without magic week numbers:** advance to the next week *in this season that has
games*. Roll the season over only when no later week exists **and** the current week is
postseason. Every other case becomes "nothing to advance to yet — sync first," a message
instead of a destructive write.

### Super Bowl label off-by-one

Postseason maps as `espn_week + 18`, and ESPN's postseason weeks are 1 Wild Card,
2 Divisional, 3 Conference, 4 Pro Bowl, 5 Super Bowl (verified against the 2025 season).
So internal 22 is the **Pro Bowl** and 23 is the **Super Bowl** — but `index.html:111`
labels 22 "Super Bowl" and lets 23 fall through to a bare "Week 23". Relabel: 22 → Pro
Bowl, 23 → Super Bowl. The `add-game` form's `max="22"` becomes `max="23"`, and its
`min="1"` becomes `min="-4"`.

## Testing

- `tests/test_auth.py` — rewrite for the new rules: valid name + 4-digit code signs in;
  an unknown name is rejected without creating an account; a non-4-digit code is refused
  at set time; 10 wrong codes locks the name for 15 minutes; a correct code after a
  successful sign-in resets the counter; admin set-code and unlock work and are refused
  for non-admins.
- `tests/test_multiuser.py` — repoint its login helper at the name + code form.
- New coverage: preseason week mapping round-trips (internal ↔ ESPN, both directions);
  a completed preseason game leaves `teams.elo` unchanged; `advance_week` refuses to roll
  over from preseason and from an unsynced mid-season week, and does roll over after the
  Super Bowl.
- **Isolation regression test** — the one that matters most. Seed a season containing both
  a completed preseason game and a completed regular game, with a pick and a model
  prediction on each, then assert that `get_scoreboard`, `get_leaderboard`, and
  `get_model_accuracy` each return regular-season-only totals, and that `teams.elo`
  reflects only the regular game. This is the test that would have caught the
  `get_model_accuracy` omission.

## Out of scope

- Per-person magic links, QR codes, device pairing codes — considered and dropped in
  favour of the shared link + code
- Any change to the Elo model, backfill, or the prediction models
- Self-signup: the roster is admin-managed
