# Preseason live test + magic-link login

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

`get_scoreboard` and `get_leaderboard` take a `phase` argument that filters on the
same column: `season_type = 1` for the preseason board, `season_type >= 2` for the
regular board. The page renders whichever phase the displayed week belongs to, with a
label making clear that preseason points do not carry into the season.

## Part 2 — Magic-link login

Replaces name + PIN + invite code. The PIN was added to prevent impersonation
(commit `392d195`); a per-user secret link preserves attributable picks while removing
everything there is to type or forget.

### Identity

`users` gains `login_token TEXT UNIQUE`, minted with `secrets.token_urlsafe(16)`.
Existing users get one backfilled at startup so no picks or leaderboard history are
lost.

Deleted: `pin_hash` column, `set_user_pin` / `verify_user_pin` / `clear_user_pin`,
routes `/login` and `/reset-pin`, `templates/login.html`, and the
`ELOGIM_INVITE_CODE` env var.

### Routes

- `GET /j/<token>` — resolves the user, sets `session["user_id"]`, marks the session
  permanent (`PERMANENT_SESSION_LIFETIME` = 365 days), then **redirects to `/`** so the
  token does not linger in the address bar, browser history, or a screenshot.
  A `Referrer-Policy: no-referrer` header prevents outbound leakage.
- No login form exists. A visitor with neither session nor token gets a static
  "You need an invite link" page, HTTP 403. With nothing to type, nobody can typo
  themselves into a phantom account.

`before_request` drops its `login` exemption and gains one for the join route and the
no-invite page.

### Admin "Players" panel

On the main page, gated by the existing `g.is_admin`:

- Add a player by name → account created → full link displayed with a Copy button
- Roster list with per-person Copy, **QR code**, and **Rotate** (rotate invalidates the
  old link, for when a link reaches someone it shouldn't)

The QR makes in-person setup trivial: the admin screen shows the code, a family member
points a phone camera at it, done — no texting required.

### Second-device access

The session cookie is per-device, so device 2 needs the link again. A 22-character
token cannot reasonably be retyped, so:

- Signed-in users get a **"Sign in on another device"** item showing their own link with
  a Copy button and a QR code.
- If someone is signed in nowhere and lost their link, the admin re-sends from the
  Players panel.

Device pairing codes were considered and deliberately deferred — they are the only way
to make a lost link fully self-service, but they are the largest chunk of new surface in
this plan and not worth it for a six-person, two-week test.

QR rendering uses the `qrcode` package's SVG factory (no Pillow / image dependencies).

### Bootstrap

`python -m elogim.invite "Alex"` prints the sign-in URL, creating the account if new or
printing the existing link if not. This is how the first admin gets in after deploy and
the recovery hatch if that link is ever lost.

### Accepted risk

A magic link is a bearer credential: whoever holds it *is* that user, with no second
factor. For a family pick'em that is the correct trade — it is exactly what makes the
flow zero-friction — and Rotate is the remedy. This pattern should not be reused for
anything with real stakes.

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

- `tests/test_auth.py` is entirely PIN-based; rewrite against tokens — join with a valid
  token, reject an unknown token, confirm rotate invalidates the old link, confirm an
  anonymous request gets 403 rather than a login form.
- `tests/test_multiuser.py` logs in through the PIN form; repoint its helper at
  `/j/<token>`.
- New coverage: preseason week mapping round-trips (internal ↔ ESPN, both directions);
  a completed preseason game leaves `teams.elo` unchanged; preseason and regular
  leaderboards score independently; `advance_week` refuses to roll over from preseason
  and from an unsynced mid-season week, and does roll over after the Super Bowl.

## Out of scope

- Device pairing codes (see above)
- Any change to the Elo model, backfill, or the prediction models
- Email or SMS delivery of links — links are copied and sent by the admin manually
