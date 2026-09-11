# Deploying elogim

The app is a single Flask process. It speaks two database dialects:

- **SQLite** (default) — for local play and any host with a persistent disk
- **PostgreSQL** — set `DATABASE_URL` and data lives in an external database,
  which is what makes free hosting work (free tiers don't give you a disk)

## Configuration (environment variables)

| Variable | Required | Purpose |
|---|---|---|
| `SECRET_KEY` | **Yes, in production** | Signs session cookies. Generate with `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| `DATABASE_URL` | For Postgres | `postgresql://user:pass@host/db` connection string. Unset = SQLite |
| `ELOGIM_DB` | For SQLite | Path to the SQLite file. Point at a persistent volume, e.g. `/data/elogim.db` |
| `ELOGIM_ADMIN_USERS` | **Yes, in production** | Comma-separated usernames that can advance weeks, fetch a week from ESPN, add games, enter manual scores, and manage the player roster. See [Admin access](#admin-access) — unset means *nobody* on a deploy, and *everybody* only when running locally |
| `ELOGIM_SYNC_TOKEN` | Optional | Lets an external cron hit `/sync` (GET or POST) without logging in — see step 3 |
| `PORT` / `ELOGIM_HOST` / `ELOGIM_DEBUG` | Optional | Dev-server settings for `python -m elogim.app` only |

## Admin access

`ELOGIM_ADMIN_USERS` is a comma-separated allowlist of usernames (matched
case-insensitively) that may advance the week, fetch a week's schedule from
ESPN, add games, enter manual scores, and add players / reset their sign-in
codes / clear lockouts. Everyone else sees the picks and the boards but none
of those controls.

What happens when it is **not** set depends on where the app is running:

| Environment | Detected by | Blank `ELOGIM_ADMIN_USERS` means |
|---|---|---|
| Local / dev | neither `SECRET_KEY` nor `DATABASE_URL` is set | **everyone is an admin** — zero-config local play still works |
| Production-like | either `SECRET_KEY` or `DATABASE_URL` is set | **nobody is an admin**, and a warning is logged at startup |

The safe default matters because `render.yaml` declares the variable with
`sync: false`, so it has to be filled in by hand in the dashboard. If it were
ever left blank, the open default would hand every family member the button
that resets other people's sign-in codes.

If you lock yourself out of the admin controls, set `ELOGIM_ADMIN_USERS` to
your username and restart. The roster CLI (`python -m elogim.roster`) works
regardless and is the recovery hatch for sign-in itself.

## Option A: Render + Neon — $0/month (recommended)

Render's free web tier runs the app; Neon's free tier holds the data
(Render free services have no persistent disk, so the database must live
elsewhere). Both free tiers are ongoing, not trials.

**1. Create the database (Neon)**

- Sign up at [neon.tech](https://neon.tech) (free tier: 0.5 GB — this app
  uses a tiny fraction of that).
- Create a project, then copy the **pooled connection string** (the one with
  `-pooler` in the hostname) — it looks like
  `postgresql://user:pass@ep-xxx-pooler.region.aws.neon.tech/neondb?sslmode=require`.

**2. Deploy the app (Render)**

- Sign up at [render.com](https://render.com) and click **New → Blueprint**,
  pointing it at this GitHub repo. Render reads `render.yaml` and creates the
  free web service automatically.
- When prompted for env vars, paste your Neon string into `DATABASE_URL`
  and set `ELOGIM_ADMIN_USERS` (your username). `SECRET_KEY` and
  `ELOGIM_SYNC_TOKEN` are generated automatically.
- Your app is live at `https://<name>.onrender.com`.

**3. Keep scores fresh on game days (external cron)**

Free-tier apps spin down after 15 idle minutes. Pick **locking never
depends on this** — locks are enforced from kickoff timestamps at request
time, so the game is correct whether or not any of this is set up.

What refreshes what:

| | Runs when | Refreshes scores | Pulls the next week's schedule |
|---|---|---|---|
| Page load (`_sync_if_stale`) | anyone opens the site, if >10 min stale | yes | **no** — score-only |
| In-process poller (`elogim/tasks.py`) | every 5 min *while the process is awake* | yes | yes |
| External cron → `/sync` | on schedule | yes | yes |

The free tier sleeps after ~15 idle minutes, which takes the in-process poller
down with it. So **with no cron the practical result is: scores refresh
whenever someone opens the site, but a new week's games only appear when an
admin presses Sync ESPN.**

That is a legitimate way to run this — a button press about once a week, and
nothing about picking or scoring breaks if you forget. Skip the rest of this
step if you would rather. The cron exists to spare you the chore and to keep
scores live on a Sunday when nobody happens to have the site open.

### When it needs to run

All times **UTC**, which is what the cron services schedule in. Every NFL
kickoff falls between 12:30 and 20:30 Eastern — plus the 09:30 slot the London
games use — and a game runs about three and a half hours. In UTC that means
the league plays from roughly 13:30 to 02:30 and is finished by 06:00 the next
morning. Eastern is UTC-4 until the start of November and UTC-5 after it,
which is why these windows are an hour wider at each end than any single date
needs.

Each window opens **hours before the first kickoff it covers**. That padding is
not slack, it is the whole trick: see *Why the windows open early* below.

| Day (UTC) | Window | Ping | Covers |
|-----------|--------------|------|--------|
| Sun | 00:00-05:59 | 5 min | Saturday-night finishes |
| Sun | 06:00-12:59 | 10 min | keep-awake, then warm-up |
| Sun | 13:00-23:59 | 5 min | London games, then the Sunday slate |
| Mon | 00:00-05:59 | 5 min | Sunday Night Football |
| Mon | 19:00-23:59 | 10 min | warm-up for Monday Night Football |
| Tue | 00:00-05:59 | 5 min | Monday Night Football |
| Tue | 19:00-23:59 | 10 min | warm-up for any Tuesday makeup game |
| Wed | 00:00-03:59 | 5 min | Tuesday-night finishes |
| Wed | 19:00-23:59 | 10 min | warm-up for Thursday Night Football's eve |
| Thu | 00:00-03:59 | 5 min | Wednesday-night finishes |
| Thu | 04:00-15:59 | 10 min | keep-awake, then warm-up |
| Thu | 16:00-23:59 | 5 min | Thanksgiving afternoon games |
| Fri | 00:00-05:59 | 5 min | Thursday Night Football |
| Fri | 06:00-15:59 | 10 min | keep-awake, then warm-up |
| Fri | 16:00-23:59 | 5 min | Black Friday and a Friday Christmas |
| Sat | 00:00-05:59 | 5 min | Friday-night finishes |
| Sat | 06:00-15:59 | 10 min | keep-awake, then warm-up |
| Sat | 16:00-23:59 | 5 min | the December Saturday slates (Weeks 15-18) |

Thursday through Sunday there are no gaps at all: the instance is awake
continuously from Wed 19:00 to Mon 05:59. That is deliberate, and it is the
only thing that actually prevents a cold open — see *Why the warm-up leg
cannot warm anything* below.

That is ~127 hours a week, ~550 a month. Render's free allowance is 750 a
month **shared across every free service in the workspace**, so this leaves
roughly 200 hours of headroom. Check the other free services in the workspace
before spending any more of it: as of 2026-09-11 `baisball` was the only other
one, and it is password-gated and effectively idle apart from one daily deploy,
so call it ~30 hours a month. That is the whole basis for the 200 being safe —
if another free service appears, this budget is wrong.

Do **not** close the gaps and ping around the clock. A 31-day month at 24/7 is
744 hours against a 750 limit, and blowing the limit suspends *every* free
service in the workspace until the 1st of the next month. That trades a
five-minute sync delay for a multi-week outage.

### Why the windows open early

A cold start costs 30-60 seconds. cron-job.org's free tier cuts every request
at 30 seconds and will not let you raise it. So a ping that lands on a sleeping
instance **cannot** succeed — the only question is whether it at least wakes
the service for the ping after it, and that is not reliable:

- **Tue 2026-09-08, 22:00** — first ping 503'd, but it did trigger the wake;
  the instance was live 65 s later and the 22:05 ping returned 200.
- **Sun 2026-09-06, 13:00** — 26 consecutive pings over two hours never woke
  it. The instance stayed down from 06:10 until 16:31, when ordinary browser
  traffic finally brought it up. The whole Sunday afternoon slate went
  un-synced, and the job disabled itself partway through (see below).
- **Thu 2026-09-10, 13:00** — the same two hours again, and this time with
  the response headers saved. See below.

Since you cannot count on the second ping, do not try. Open the window early
enough that a wake-up failure that long still resolves before anything is at
stake, and let the pings that matter arrive at an instance that is already up.

**During the preseason**, replace the whole table with Thu/Fri/Sat/Sun
23:00-23:59 in August: preseason kickoffs cluster in one evening slot.

### There are two different 503s, and only one is a cold start

Turning on *Save responses* paid for itself on 2026-09-10. Every one of that
afternoon's 26 failures carried the same header:

```
x-render-routing: hibernate-wake-error
```

That is not a cold start that ran out of clock. `hibernate-wake` is the router
holding your request while the instance boots; `hibernate-wake-error` is the
router giving up on the wake itself. The tell is the timing: these answered in
440-1000 ms, far too fast to be 30 seconds of anything, and Render's log for
the service is **completely empty** from the 04:10 shutdown to 15:15 — across
all 26 pings no container was ever started. Nothing about the app was involved.
It cannot be fixed in the app, and re-deploying will not clear it.

So read the saved header before theorising:

| Header | What happened | What to do |
|---|---|---|
| `x-render-routing: dynamic` | request reached the app | it is an app problem — read the body |
| `hibernate-wake` | instance was booting, 30 s ran out | normal; the sacrificial first ping |
| `hibernate-wake-error` | Render could not wake the instance at all | nothing app-side; see below |

The wake outage ends on its own, and the recorded ones ran long: 2026-09-06
went at least 3 h 31 m (until browser traffic landed), 2026-09-10 at least
2 h 15 m (until a manual request at 15:15 woke it in ~30 s and the 15:20 sync
returned 200 in 1.6 s). Both were ended by an *outside* request rather than by
the cron, so the true length of each is unknown — they may have gone on longer.

### Opening early does not stop the job killing itself

This is the part 2026-09-10 made clear. Opening the window hours early works
exactly as intended for the pings that matter: nothing was at stake at 13:00
on a Thursday, and the Thursday-night kickoff was still nine hours out. It does
nothing at all about the **25-consecutive-failure auto-disable**, because the
warm-up leg fires every five minutes just like the live leg does. 25 failures
at 5-minute spacing is 2 h 05 m, which is shorter than either wake outage on
record. So a long enough outage during the warm-up hours will reliably switch
the job off — and it stays off for the live hours, which is the actual damage.
On 2026-09-10 the job disabled itself at 15:05 with the window open to 23:59.

So on 2026-09-11 every mixed window was **split into two jobs**: a warm-up leg
on 10-minute spacing and a live leg on 5. The hours did not move. Two things
come out of that, and the second matters more than the first.

**The fuse is twice as long.** Warm-up hours need the process awake, not
five-minute scores. Render hibernates after **15 idle minutes**, so anything
under 15 keeps it up; 10 is the floor worth using, because 15 sits exactly on
the boundary and will sometimes lose the race to scheduler jitter. At
10-minute spacing 25 failures takes 4 h 10 m instead of 2 h 05 m.

**The blast radius is now one leg, not the whole day.** This is the real win.
Each job counts its own failures, so a warm-up leg that kills itself no longer
takes the live hours with it — the live leg is a separate job that still fires
on schedule. Under the old single-job layout, 13:00 killing itself at 15:05
silenced everything through 23:59. Under the split, the same outage costs the
warm-up hours and the afternoon still syncs.

How much each leg can actually absorb in one day:

| Leg | Pings in window | Can it self-disable in one day? |
|---|---|---|
| Thu/Fri/Sat warm-up 13:00-15:59 | 18 | **No** — the window ends first |
| Sun warm-up 08:00-12:59 | 30 | Yes, at ~12:10 — but the 13:00 live leg is untouched |
| Mon/Tue/Wed warm-up 19:00-23:59 | 30 | Yes, at ~23:10 — but the overnight leg is untouched |
| Live legs (5 min) | 96-132 | Only if a wake outage outlives the whole warm-up leg |

The live legs are the ones that would hurt, and they are also the ones least
exposed: each opens onto an instance its warm-up leg has been pinging for
three to five hours, so it should never meet a cold start at all.

None of this is a fix, only a longer fuse and a smaller blast radius. The fix
is to stop hibernating: Render's Starter tier does not sleep, so there is no
wake to fail and no failure spiral to survive. Until then, the
disable-notification is what keeps an outage to one afternoon instead of one
season.

### Why the warm-up leg cannot warm anything

Three cold opens, three failures, none of them ended by the cron:

| Window opened | Outage | Ended by |
|---|---|---|
| Sun 2026-09-06 13:00 | ≥3 h 31 m | browser traffic at 16:31 |
| Thu 2026-09-10 13:00 | ≥2 h 15 m | a manual request at 15:15 |
| Fri 2026-09-11 13:00 | ~1 h 35 m | a manual request at ~14:35 |

That is the whole design assumption falsified. "Open the window early so the
sacrificial ping wakes the instance for the ones that matter" only works if a
ping can wake it. These get `hibernate-wake-error` in 400-1000 ms and no
container is ever started, however many of them you send. A held request from
a browser does wake it; a cron ping never has. Why the two differ is
Render-side and not visible from the dashboard.

It is *not* a Cloudflare edge problem — worth recording, because it looks like
one. Every cron ping routes through Paris (`CF-RAY: ...-CDG`), so a broken edge
is the obvious theory. It is wrong: the successful pings come through the same
CDG edge. Warm instance, 200 from CDG; hibernating instance, wake-error from
CDG. The edge is not the variable.

So the padding hours are not a warm-up in any meaningful sense — they are just
where the failures are cheapest. **The only thing that prevents a cold open is
never going to sleep in the first place**, which is why the Thu-Sun windows
were joined up on 2026-09-11 into one continuous stretch from Wed 19:00 to
Mon 05:59. Across those four days no wake is ever needed, so there is no wake
to fail. They cover Thursday Night Football, the whole Sunday slate, Sunday
Night Football, the December Saturday slates, Thanksgiving and Black Friday.

Mon, Tue and Wed still open cold at 19:00, and deliberately so: closing those
three gaps as well means 24/7, which is ~730 hours against a 750 cap that
another service is also drawing on. The exposure is understood and ranked
last — each of those evenings is warm-up for a kickoff after midnight UTC, so
an outage of the length seen so far has hours to clear before anything is at
stake. **Monday is the one to watch**, because Monday Night Football sits
behind it; if a Monday outage ever runs past 23:59, pull that window's opening
back from 19:00 to 15:00 (~4 hours a week) rather than closing the gap.

### Setting up cron-job.org from scratch

[cron-job.org](https://cron-job.org) is the recommendation because it is free,
honours 5-minute intervals, *and* lets you restrict which hours run — so the
app still sleeps overnight instead of burning the month's instance-hours.

*Button names may have drifted since this was written; the settings are what
matter, not the labels.*

**a. Get the sync token.** In the Render dashboard open the `elogim` service →
**Environment**. `ELOGIM_SYNC_TOKEN` was generated for you at deploy time
(`render.yaml` declares it `generateValue: true`). Reveal and copy it. If it
is missing, add it yourself with any long random string
(`python3 -c "import secrets; print(secrets.token_hex(32))"`) and restart the
service.

**b. Make an account** at cron-job.org and confirm the email. The free tier
covers everything below.

**c. Create the first job.** *Create cronjob*, then set:

  - **URL** — `https://<name>.onrender.com/sync`
  - **Request method** — GET. The endpoint accepts GET *only* with the token;
    a tokenless GET is refused, so the URL fails closed if the token is ever
    dropped, and a crawler or a link prefetcher cannot drive a state change.
  - **Headers** — add `Authorization` with the value `Bearer <the token from
    step a>`. The `Bearer ` prefix is **required**: `_has_sync_token` in
    `app.py` only reads a header that starts with it, so pasting the bare token
    leaves the header inert. Worse, it fails silently if the URL still carries
    `?token=...` — the query string satisfies the check on its own, everything
    looks fine, and the token keeps landing in Render's access logs, which is
    the one thing the header exists to prevent. Use the header **and** leave
    the query string off the URL. (Note the precedence if you ever set both:
    the query string wins, so a stale `?token=` will out-vote a correct
    header and break the sync the moment you rotate.)
  - **Schedule** — custom: the days and hours of **job 1** from the table in
    step d, with that row's minute list — every 5 (`0,5,10,…,55`) on a live
    leg, every 10 (`0,10,…,50`) on a warm-up leg.
  - **Timeout** — 30 s, which is the free-tier maximum and cannot be raised.
    Plan around it rather than against it; see *Why the windows open early*.
  - **Notifications** — turn on failure notifications. `/sync` answers 500 when
    it cannot reach ESPN, so the cron doubles as an alarm on a broken sync.
    **Also turn on the notification for the job being disabled.** cron-job.org
    disables a job automatically after 25 consecutive failures, and a sleeping
    free instance can produce 25 failures in about two hours. That is exactly
    how the Sunday 2026-09-06 slate was lost: the job switched itself off at
    15:05 with the window open until 23:59, and nothing said so. This alert is
    the difference between a five-minute blip and a silently dead afternoon.
    It is also the only thing that caught the identical 2026-09-10 recurrence
    — same job, same 15:05, same open window. Re-enabling is a toggle in the
    dashboard, but nothing re-enables it for you — and the toggle alone is not
    proof of anything, because the next ping may still land on a hibernating
    instance. Watch one run go green before you call it fixed.

**d. Repeat for jobs 2 to 8.** A cron schedule is a cross-product of the days
and the hours you tick, so one job cannot hold a different window on different
days. These eight are exactly the windows above, grouped by the window they
share:

| Job | Days (UTC) | Hours (UTC) | Ping | Covers |
|---|---|---|---|---|
| 0 | Thu, Fri, Sat | 04:00-12:59 | 10 min | keep-awake |
| 1 | Thu, Fri, Sat | 13:00-15:59 | 10 min | warm-up |
| 2 | Thu, Fri, Sat | 16:00-23:59 | 5 min | Thanksgiving and Christmas afternoons, Black Friday, the December Saturday slates |
| 3 | Fri, Sat, Sun, Mon, Tue | 00:00-05:59 | 5 min | Thursday Night Football, Friday- and Saturday-night finishes, Sunday Night Football, Monday Night Football |
| 4 | Sun | 06:00-12:59 | 10 min | keep-awake, then warm-up |
| 5 | Sun | 13:00-23:59 | 5 min | London games, then the Sunday afternoon slate |
| 6 | Mon, Tue, Wed | 19:00-23:59 | 10 min | the run-up to Monday night, and midweek makeups |
| 7 | Wed, Thu | 00:00-03:59 | 5 min | Tuesday- and Wednesday-night finishes |

As cron expressions, for a service that takes them (`0` = Sunday):

```
*/10 4-12  * * 4,5,6
*/10 13-15 * * 4,5,6
*/5  16-23 * * 4,5,6
*/5  0-5   * * 5,6,0,1,2
*/10 6-12  * * 0
*/5  13-23 * * 0
*/10 19-23 * * 1,2,3
*/5  0-3   * * 3,4
```

Job 0 is the keep-awake leg. On Fri and Sat its 04:00-05:59 hours overlap the
overnight leg, which is deliberate and free: those hours are already awake, so
the duplicate pings cost no instance time and let one job cover Thursday's
04:00 start (the late leg ends at 03:55) and Fri/Sat's 06:00 start in a single
cross-product.

Jobs 3 and 7 never need their own warm-up: every window they open is preceded
by a window on the day before, so the instance is already awake when midnight
comes round. That is also why they are 5-minute legs with no 10-minute
sibling — they never meet a hibernating instance.

Job 6 has no live sibling either, for the opposite reason: every Mon/Tue/Wed
evening kickoff lands after midnight UTC, inside job 3's window. The whole
19:00-23:59 stretch is warm-up, so all of it runs at 10 minutes.

The split points are set so no kickoff can ever land on a 10-minute leg. The
earliest Sunday kickoff is the London 09:30 Eastern slot (13:30 UTC), so
Sunday goes live at 13:00. The earliest Thu/Fri/Sat kickoff is 12:30 Eastern,
which is 17:30 UTC in November and December when those slates actually happen,
so those days go live at 16:00 — an hour and a half of margin, and still
correct if one ever lands during EDT.

**e. Check it works.** Turn on *Save responses* first — without it a failure
leaves you nothing but a status line, which is most of why the 2026-09-06
outage took a log dig to reconstruct. Then fire one job by hand (*Test run*,
or wait for the next firing) and read the response body: a working sync
answers with JSON containing `"ok"`. A 405, or a redirect to `/login`, means
the token is not reaching the endpoint — check the `Bearer ` prefix in step c.

A 503 that comes back in well under a second is not a broken sync: it is
Render's router turning away a request for a sleeping instance. Test-run it
again a minute later and it should answer 200. If it still 503s after several
minutes, the instance is refusing to wake and only browser traffic or a manual
deploy will bring it back — that is the failure the early windows exist to keep
away from kickoff, not something a longer timeout would have fixed.

The repo keeps a second smoke test for this: the **Sync scores now** workflow
in GitHub Actions (`.github/workflows/sync-ping.yml`, manual trigger only). It
fetches the same URL by GET and fails loudly if the deployed build will not
accept it. It needs a repository secret `ELOGIM_SYNC_URL` set to
`https://<name>.onrender.com/sync?token=<ELOGIM_SYNC_TOKEN>`.

**If you would rather run leaner**, jobs 2 and 3 alone (drop job 1, and trim
job 2 to Mon/Tue/Fri) come to ~30 hours a week and catch every ordinary
Thursday/Sunday/Monday game. What that drops is the calendar oddities —
Thanksgiving, Black Friday, Christmas, the December Saturdays — and missing
one is not silent: nobody's picks are affected, scores simply stay stale until
the next window or the next time anyone opens the site.

### Why not GitHub Actions

This *was* a scheduled GitHub Actions workflow. GitHub runs scheduled
workflows best-effort and deprioritises them heavily: measured over one August
night, a `*/10` schedule fired a median of **46 minutes** apart and once went
**81**. Render sleeps at ~15 minutes idle, so the pings neither kept it warm
nor kept scores fresh — neither thing they existed to do. The workflow file
survives as the manual smoke test described in step e.

### Other services

**UptimeRobot** works too and is simpler to set up (5-minute checks, free),
but its free tier cannot restrict monitoring to certain hours — it will ping
around the clock and hold the service awake 24/7. That is ~730 instance-hours
a month against Render's 750, so only do it if this is the only free service
in the workspace.

The only visible free-tier tradeoff: the first visit after idle takes
~30-60 s while Render wakes the service. During game windows the cron
keeps it warm.

**Free-tier limits to know:** Render gives 750 instance-hours/month per
workspace (enough to run this one service continuously) and Neon's free
compute autosuspends when idle (adds ~500 ms to the first query after a
quiet period).

## Option B: Fly.io — ~$2-3/month, no cold starts

Always-on machine + volume-backed SQLite. Requires
[flyctl](https://fly.io/docs/flyctl/install/):

```bash
fly launch --no-deploy --copy-config   # accept the existing fly.toml
fly volumes create elogim_data --size 1
fly secrets set SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")
fly secrets set ELOGIM_ADMIN_USERS=yourname
fly deploy
```

## Option C: any Docker host (a VPS, a home server)

```bash
docker build -t elogim .
docker run -d --name elogim \
  -p 8080:8080 \
  -v elogim_data:/data \
  -e SECRET_KEY=<random hex> \
  -e ELOGIM_ADMIN_USERS=yourname \
  --restart unless-stopped \
  elogim
```

Uses volume-backed SQLite by default; set `DATABASE_URL` to use Postgres
instead. Put a TLS proxy (Caddy, nginx) in front for HTTPS.

> **Important (all options):** run a single instance / gunicorn worker
> (`-w 1`, already set everywhere here). The background score poller starts
> per-process; multiple workers would apply Elo updates concurrently. One
> worker with threads easily handles a friends-and-family user count.

## First boot

There is no self-signup: players are a roster managed by an admin, and the
admin panel can only be reached by someone already signed in. On a fresh
deploy, use the roster CLI to create yourself:

```bash
python -m elogim.roster "Alex" 1234
```

1. Run the command above (on the host, or locally with `DATABASE_URL`
   pointed at your Neon database) to create the first player. Use a
   username that's also listed in `ELOGIM_ADMIN_USERS` so you land with
   admin controls.
2. Open the site and sign in with that name and 4-digit code.
3. Click **Sync ESPN**. One press catches the season up: results for any
   past week that's missing them, the week in progress, and next week's
   schedule — the slate people still have picks to make on. On a brand-new
   database it may take a few passes to work through the whole backlog; the
   button counts down the weeks left and reloads when it's done. Every week
   it pulls appears in the week nav; **Advance to Next Week** makes one of
   them the week everyone lands on.
4. Add everyone else from the **Players** panel on the main page — each
   gets a name and a 4-digit code you set for them. Share the URL; players
   sign in with their name and that code.

## Roster management

Sign-in is a shared link plus a per-player 4-digit code. There is no invite
code and no self-signup — players are created and managed by an admin, either
from the **Players** panel (add, reset a code, clear a lockout) or with the
roster CLI, which is also the recovery hatch if every account gets locked out:

```bash
# On the host (or locally with DATABASE_URL pointed at Neon)
python -m elogim.roster --list          # show the roster
python -m elogim.roster "Alex" 1234     # create, or reset an existing code
```

## Keeping a live database in step with the code

A deployed database only gains a new column through the in-place adds in
`elogim.data`, which run on every boot. A column that reaches the schema
without one never lands: `CREATE TABLE IF NOT EXISTS` does nothing to a table
that already exists. That is how the deployed Neon database went a whole
release without `pregame_home_prob` — every local SQLite copy had it, so
nothing caught it until a query hit the live database.

The reconcile CLI reports that kind of drift, and the data a removed feature
left behind, without changing anything:

```bash
# On the host (or locally with DATABASE_URL pointed at Neon)
python -m elogim.reconcile                                # report only
python -m elogim.reconcile --apply                        # migrate, freeze lines
python -m elogim.reconcile --apply --drop-retired-models  # also delete dead rows
```

`--apply` is safe to repeat: adding a column that exists, or freezing a model
line that is already frozen, does nothing. It also refuses to invent a line
for a finished game once a result has moved the ratings — by then the
pre-kickoff forecast is unrecoverable, so the game keeps no line rather than a
wrong one. `--drop-retired-models` deletes rows and is opt-in for that reason.

## Backups

- **Neon:** free tier keeps point-in-time restore history; you can also
  `pg_dump "$DATABASE_URL" > backup.sql` anytime.
- **Fly/Docker (SQLite):**
  `sqlite3 /data/elogim.db '.backup /data/backup.db'` and copy the file off.

## Moving hosts later

The app doesn't care where it runs — repoint `DATABASE_URL` (or copy the
SQLite file) and redeploy. `pg_dump`/`pg_restore` moves Postgres data;
switching between SQLite and Postgres just means re-syncing schedule data
from ESPN and having players re-make current-week picks (or writing a
one-off copy script).
