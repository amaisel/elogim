# Deploying elogim

The app is a single Flask process. It speaks two database dialects:

- **SQLite** (default) — for local play and any host with a persistent disk
- **PostgreSQL** — set `DATABASE_URL` and data lives in an external database,
  which is what makes free hosting work (free tiers don't give you a disk)


**Contents**

- [Configuration (environment variables)](#configuration-environment-variables)
- [Admin access](#admin-access)
- [Option A: Render + Neon, $0/month (recommended)](#option-a-render--neon--0month-recommended)
  - [When it needs to run](#when-it-needs-to-run) and [why the windows open early](#why-the-windows-open-early)
  - [Pick reminders](#pick-reminders) and [the app's address](#repository-variable-the-apps-address)
  - [The failure that answers 200](#the-failure-that-answers-200)
  - [Setting up cron-job.org from scratch](#setting-up-cron-joborg-from-scratch)
- [Option B: Fly.io](#option-b-flyio--2-3month-no-cold-starts)
- [Option C: any Docker host](#option-c-any-docker-host-a-vps-a-home-server)
- [First boot](#first-boot) and [roster management](#roster-management)
- [Keeping a live database in step with the code](#keeping-a-live-database-in-step-with-the-code)
- [Backups](#backups) and [moving hosts later](#moving-hosts-later)

## Configuration (environment variables)

| Variable | Required | Purpose |
|---|---|---|
| `SECRET_KEY` | **Yes, in production** | Signs session cookies. `wsgi.py` (gunicorn) refuses to start without it. Generate with `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| `DATABASE_URL` | For Postgres | `postgresql://user:pass@host/db` connection string. Unset = SQLite |
| `ELOGIM_DB` | For SQLite | Path to the SQLite file. Point at a persistent volume, e.g. `/data/elogim.db` |
| `ELOGIM_ADMIN_USERS` | **Yes, in production** | Comma-separated usernames that can advance weeks, fetch a week from ESPN, add games, enter manual scores, and manage the player roster. See [Admin access](#admin-access) — unset means *nobody* on a deploy, and *everybody* only when running locally |
| `ELOGIM_SYNC_TOKEN` | Optional | Lets an external cron hit `/sync` (GET or POST) without logging in — see step 3 |
| `ELOGIM_DB_CONNECT_TIMEOUT` | Optional | Seconds to wait for a Postgres connection before giving up. Default 10; `0` restores libpq's unbounded wait. Ignored if `DATABASE_URL` already sets `connect_timeout` |
| `ELOGIM_CLIENT_IP_HEADER` | Optional | Header that carries the player's real address, for the sign-in rate limit. Default `CF-Connecting-IP` on Render (set by Cloudflare, which fronts Render and refuses forged values), unset elsewhere. Only name a header your own proxy sets |
| `ELOGIM_PROXY_HOPS` | Optional | Used when no header is named: how many proxies append to `X-Forwarded-For`. Default 1 on a deploy (e.g. Fly), 0 locally |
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

| | Runs when | Refreshes scores | Pulls the upcoming weeks' schedules |
|---|---|---|---|
| Page load (`_sync_if_stale`) | anyone opens the site, if >10 min stale | yes | only a week that is **missing**, and only one per visit |
| In-process poller (`elogim/tasks.py`) | every 5 min *while the process is awake*; writes only when the scoreboard changed, or every 3 h | yes | yes, the next two |
| External cron → `/sync` | on schedule | yes | yes, the next two |

The poller asks ESPN every five minutes but opens the database only when the
current week's scoreboard (game ids, statuses, scores) differs from what it
last wrote, or three hours have passed (`QUIET_RESYNC`). Neon's free compute
suspends after five idle minutes and allows 100 CU-hours a month. A write
every five minutes kept it awake whenever the app was, and September 2026 was
on pace for ~87 of the 100 before this.

The cron pings get the same treatment, since each one used to open a
connection before the route even ran. A token GET to `/sync` answers
`{"ok": true, "rested": true}` without touching the database when the poller
has confirmed the scoreboard in the last ten minutes and a full cron sync
ran within three hours. It still answers 200, and it still keeps the
instance awake, which is what the ping is for. The first ping after a wake
always does the full sync. The Sync button in the page never rests. If
Neon's usage page ever runs close again, look here first.

A resting ping is ~26 bytes (`{"ok":true,"rested":true}`); a full sync is
~100. If the request log shows every cron `/sync` at the full size, the
pings are not resting. That happened from 2026-09-24 to 09-27: Render's
default `GUNICORN_CMD_ARGS` includes `--preload`, which started the poller in
the gunicorn master, where the worker could not see it. `elogim/tasks.py` now
moves the poller into the worker at fork time. The startup log names the pid
the poller starts in, and with `--preload` it shows twice: once for the
master, then once for the worker, directly above "Booting worker with pid: N".
That second line must carry the same N. A single "poller started" line with
the master's pid means the poller never moved.

Two weeks ahead, not one, so a week is on the board well before anyone needs
to pick it — and so a cron outage the length of the ones below costs nothing.
That count is `SYNC_AHEAD_WEEKS` in `elogim/app.py`; it is paid for out of the
same 30-second request budget as the backfill, so raising it means lowering
`MAX_BACKFILL_WEEKS` to match.

The free tier sleeps after ~15 idle minutes, which takes the in-process poller
down with it. So **with no cron the practical result is: scores refresh
whenever someone opens the site, and a missing upcoming slate is pulled on the
first page load that notices it, but everything else waits for a signed-in
player to press Sync ESPN.**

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

| Day (UTC) | Awake | Asleep | Covers |
|---|---|---|---|
| Sun | 00:00-23:59 | — | Saturday-night finishes, London games, the Sunday slate |
| Mon | 00:00-05:59, 15:00-23:59 | 06:00-14:59 | Sunday Night Football, then warm-up for Monday night |
| Tue | 00:00-05:59, 19:00-23:59 | 06:00-18:59 | Monday Night Football, then warm-up for a Tuesday makeup |
| Wed | 00:00-03:59, 19:00-23:59 | 04:00-18:59 | Tuesday-night finishes, then warm-up for Thursday's eve |
| Thu | 00:00-23:59 | — | Wednesday-night finishes, Thanksgiving afternoon |
| Fri | 00:00-23:59 | — | Thursday Night Football, Black Friday, a Friday Christmas |
| Sat | 00:00-23:59 | — | Friday-night finishes, the December Saturday slates |

Four days are covered end to end; only Mon/Tue/Wed have a daytime gap, and the
gap is well inside 02:00-14:00 Eastern, when the league never plays. Every
kickoff and every finish in the season — TNF, the Sunday slate, SNF, MNF,
London, Thanksgiving, Black Friday, the Saturday slates — falls inside an
awake window.

Monday's gap is deliberately the shortest of the three. It opens at 15:00
rather than 19:00 because Monday Night Football is the only kickoff sitting
directly behind a cold open, and a 19:00 open left almost no margin: on
2026-09-14 the outage cleared at 00:10 against an 00:15 kickoff. Opening at
15:00 turns 5 h 15 m of runway into 9 h 15 m, which covers every outage
length on record twice over. See *Keep a cold-opening window under 25 pings*.

That is **131 hours a week, ~573 a month** (three sleep gaps, so three
spin-down tails of 15 min on top of the pinged hours). Render's free allowance
is 750 a month **shared across every free service in the workspace**, which
leaves ~177 hours — about 24% headroom for browser traffic and restarts.

Before adding a window, check the workspace, not just this service: the only
other free service here (`baisball`) is dormant and served no requests at all
in the week this was measured, so effectively all 750 are elogim's. That stops
being true the moment something else in the workspace starts staying awake.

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
- **Thu 2026-09-10, 13:00** — 26 pings over two hours, same again. This is the
  one with the response headers saved, so it is the best-documented of the
  three: Render's log for the service is **completely empty** from the 04:10
  shutdown to 15:15, meaning no container was ever started across any of the
  26. The job disabled itself at 15:05 with the window open until 23:59.
- **Mon 2026-09-14, 19:00** — the same thing for five hours. The instance slept
  at 06:10 and every ping from 19:00 to 00:10 came back 503 in under a second.
  *Fast* is the tell: a cold start that is merely slow burns the full 30 s and
  times out, so a sub-second 503 is not a timeout at all — it is Render
  declining to wake the instance. The 19:00-23:59 job hit 25 failures and
  switched itself off at 23:10; the 00:15 ping finally woke it in 26.5 s.

Since you cannot count on the second ping, do not try. Open the window early
enough that a wake-up failure that long still resolves before anything is at
stake, and let the pings that matter arrive at an instance that is already up.

**Check the routing header before you dig.** Render says which of these you
are looking at, in a response header the dashboard does not show:

```
curl -sS -D - -o /dev/null https://<name>.onrender.com/health | grep -i x-render-routing
```

`x-render-routing: hibernate-wake-error` means Render tried to wake the
hibernating instance and the wake itself failed — nothing is wrong with the
app, the token, or the schedule, and redeploying fixes nothing. Every outage
above that never woke was this. It clears on its own, but it has stayed
broken for five hours, so treat it as an outage to wait out rather than a bug
to chase. Turning on *Save responses* is what makes this visible after the
fact: cron-job.org stores the headers with each execution, so the same line is
in the job's history.

The header is on the 503 itself, so a job whose last run failed has it already;
if the instance is awake again by the time you look you will get no
`x-render-routing` line at all, which is the healthy case.

There are three values worth knowing, and only one of them is a cold start:

| Header | What happened | What to do |
|---|---|---|
| `x-render-routing: dynamic` | the request reached the app | it is an app problem — read the body |
| `hibernate-wake` | the instance was booting and the 30 s ran out | normal; the sacrificial first ping |
| `hibernate-wake-error` | Render could not wake the instance at all | nothing app-side; wait it out |

**No cold open has ever been ended by the window that was failing.** That is
the part worth internalising, because it falsifies the obvious reading of
*open the window early*:

| Window opened | Outage | Ended by |
|---|---|---|
| Sun 2026-09-06 13:00 | ≥3 h 31 m | browser traffic at 16:31 |
| Thu 2026-09-10 13:00 | ≥2 h 15 m | a manual request at 15:15 |
| Fri 2026-09-11 13:00 | ~1 h 35 m | a manual request at ~14:35 |
| Mon 2026-09-14 19:00 | ~5 h | a ping — but at 00:15, from the *next* window |
| Tue 2026-09-15 19:00 | ~5 h | a ping — but at 00:00, from the *next* window |

Three were ended by a request from outside the cron entirely. The last two are
the closest thing to a counter-example and still make the point: both ran the
full evening — all 30 pings, 19:00 to 23:50, every one a sub-second 503 — and
the ping that finally worked belonged to the next window, after midnight. The
padding hours bought nothing in any of the five.

Two of those five are consecutive nights at the same window, which is the best
estimate of the rate available: a cold open failing is normal, not rare, and
~5 h is the length to plan around.

A held request from a browser does wake it; a ping that gets
`hibernate-wake-error` in 400-1000 ms does not, however many you send in a
row. Why the two differ is Render-side and not visible from the dashboard. So
the padding hours are not a warm-up in any meaningful sense — they are simply
where the failures are cheapest, and the only thing that actually prevents a
cold open is never sleeping in the first place.

**It is not a Cloudflare edge problem.** Worth recording because it looks
exactly like one and costs an afternoon to rule out twice. Every cron ping
routes through Paris (`CF-RAY: ...-CDG`), so a broken edge is the first
theory anyone forms. It is wrong: the *successful* pings come through that
same CDG edge. Warm instance, 200 from CDG; hibernating instance,
wake-error from CDG. The edge is not the variable.

**The actual fix is money.** Render's Starter tier does not hibernate, so
there is no wake to fail and none of the machinery below — the window split,
the watchdog, the disable notification — needs to exist. Everything here is
working around a free tier, and it is worth re-reading that sentence before
adding a twelfth job.

**Keep a cold-opening window under 25 pings.** cron-job.org disables a job
after 25 *consecutive* failures, and nothing re-enables it. A window that opens
onto a sleeping instance is the only place a wake outage can run up that count,
so **no job that opens cold may fire 25 times in one window** — split it across
two jobs until both are under.

Only three windows a week open cold. They used to be the same window on three
days; Monday's now opens four hours earlier than the other two, for the reason
in the table's last column. Every other window starts while the instance is
already awake from the window before it:

| Day (UTC) | Asleep from | Window opens | Gap | Next kickoff behind it |
|---|---|---|---|---|
| Mon | 06:00 | 15:00 | 9 h | MNF, 00:15 — **9 h 15 m later** |
| Tue | 06:00 | 19:00 | 13 h | a Tuesday makeup, after midnight |
| Wed | 04:00 | 19:00 | 15 h | nothing until Thursday evening |

That is why this reads as a weekday problem: Thu-Sun are covered end to end, so
a wake outage on those days has nothing to fail against. Mon/Tue/Wed is the
only door the app has to open by itself.

Rank them by what is behind them, not by the size of the gap. Monday carries
MNF and so opens earliest; Wednesday's gap is the longest and matters least,
because nothing kicks off until the following evening.

At 10-minute pings, 19:00-23:59 is 30 firings — over the line, which is exactly
how the single job switched itself off on 2026-09-14. So the cold-opening hours
are **four** jobs, none of them near the threshold:

| Job | Window | Days | Interval | Pings |
|---|---|---|---|---|
| Monday early warm-up 15-16 | 15:00-16:59 | Mon | 10 min | 12 |
| Monday early warm-up 17-18 | 17:00-18:59 | Mon | 10 min | 12 |
| weeknight evening warm-up 19-21 | 19:00-21:59 | Mon, Tue, Wed | 10 min | 18 |
| weeknight evening warm-up 22-23 | 22:00-23:59 | Mon, Tue, Wed | 10 min | 12 |

Same coverage, same cadence, same instance-hours as the one job they replace on
Tue and Wed — but a wake outage lasting a whole evening now ends with every one
of them still switched on, and the 00:00 window picks straight up.

Monday's two are split for a sharper version of the same reason, and the
arithmetic is tighter than it looks: 15:00-18:59 at 10-minute pings is 24
firings, under 25 by exactly one. As a single job a fully failed Monday would
sit at 24 and trip on the *first ping of the next Monday*, a week later and
for the whole window. Split in two it sits at 12 each, which takes three
consecutive failed Mondays to reach the threshold — by which time the watchdog
has re-enabled it many times over.

The windows that open warm still count past 25 (overnight is 72, Sunday live is
132). Leave them: they only ever ping an instance that is already up, so they
cannot accumulate failures the way a cold open can.

**Splitting buys days, not immunity.** The counter is consecutive *executions*,
not failures per window, so it carries across days and a split job can still
trip on a bad run of them. The Mon/Tue/Wed 19-21 job is the worked example:
18 pings a night, so two fully failed nights is 36, and it crosses 25 partway
through the second. That is exactly where it stood after 2026-09-14 and
2026-09-15 failed back to back. Any single success resets it to zero, which is
why this is survivable rather than fatal — but it is also why the watchdog and
the disable notification in step c are not optional. The split keeps one bad
night from costing the window; the watchdog is what keeps a bad *week* from
costing it. When a job does trip,
re-enable it in the dashboard, or on the API:

```
curl -X PATCH https://api.cron-job.org/jobs/<id> \
  -H 'Authorization: Bearer <cron-job.org API key>' \
  -H 'Content-Type: application/json' -d '{"job":{"enabled":true}}'
```

The schedule and headers survive being switched off.

**Or let the watchdog do it.** `.github/workflows/cron-watchdog.yml` runs daily,
finds any `/sync` job sitting disabled *after a failed run*, and switches it
back on. Set a repository secret `CRONJOB_API_KEY` (cron-job.org → Settings →
API) or it exits without doing anything.

It deliberately lives on GitHub rather than as an endpoint on the app: a
watchdog hosted inside the thing it is watching is no use when that thing is
what is down. The scheduled-workflow drift that got the old keep-alive pings
retired — a median of about 44 minutes between firings, see `sync-ping.yml` — does not
matter here, because it only has to find a job that is already off.

It re-enables a job only when the last run *failed*, so one you switched off by
hand after a clean run (a preseason window parked until August, say) is left
alone.

### Pick reminders

Admins see **Who's in** on the standings pane for the week's open games:
each player's count of picks made, never which side. Other players do not
see it. `/picks/status` returns the same thing as JSON, to an admin or with
the sync token; any other signed-in player gets a 403.

`.github/workflows/pick-reminder.yml` (currently disabled in the Actions
tab; re-enable it there) reads it Thursday morning, Friday
midday, Saturday evening and Sunday morning (ET) and **fails the run —
which emails you — when someone still owes a pick on a game kicking off
within 36 hours**. The run summary lists players as "Player 1", "Player 2"
and so on, because run summaries are public on a public repo; set the
repository variable `ELOGIM_REMIND_SHOW_NAMES` to `1` to show names, only
while the repo is private. A run that cannot
reach the app also fails, and its summary says so rather than listing
anyone. The app has no way to contact players itself, so the nudge is yours
to send. It uses the same `ELOGIM_SYNC_TOKEN` secret and notification
setting as the freshness alarm below; set the repository variable
`ELOGIM_REMIND_WITHIN_HOURS` to change the window.

### Repository variable: the app's address

The scheduled workflows (pick reminder, freshness alarm, cron watchdog) need
to know where the app lives. That address is **not** written in the public
workflow files: set the repository variable `ELOGIM_BASE_URL` (Settings →
Secrets and variables → Actions → Variables), e.g.
`https://<name>.onrender.com`. Each workflow fails with "Not configured" and
names the variable until it is set. The watchdog takes its host from the same
variable unless `ELOGIM_SYNC_HOST` overrides it.

### The failure that answers 200

`/sync` returns **200 with `"espn_unavailable": true`** when it cannot reach
ESPN, rather than a 5xx. That is deliberate and it is the one thing not to
"fix": a 5xx would count towards the 25-consecutive-failure auto-disable
above, so an ESPN outage would switch the sync window off and leave it off
after ESPN recovered — trading a silent failure for a self-inflicted one.

So cron-job.org cannot see this failure, because there is no failing status
code to see. `.github/workflows/espn-freshness.yml` reads the body instead:
hourly, via `/sync/freshness`, emailing only when something is actually
wrong. The judgement is in `scripts/espn_freshness.py`, where
`tests/test_espn_freshness_alarm.py` can exercise it; the workflow is the
schedule and the secret. It needs a repository secret `ELOGIM_SYNC_TOKEN`
(the same value as the app's), and **Settings → Notifications → System →
Actions** switched on, or it detects problems and tells nobody.

Without the secret it **fails** rather than skipping quietly — unlike the
watchdog above, which exits 0. An unconfigured watchdog is a missing safety
net; an unconfigured alarm is worse than none, because you believe you are
covered. So the first thing it tells you is that it is not wired up yet.

It stays quiet for the shapes that are not problems, which is the whole
reason it is a script and not another cron-job.org job checking a status code:

| State | Alert? |
|---|---|
| Inside a scheduled sleep window | no — and it does not ask, see below |
| Within an hour of a window opening | no — the warm-up pings have not caught up yet |
| A `hibernate-wake-error` 503 | no — the sync jobs' own emails cover that |
| Hours stale with every game already final | no — nothing to be current about |
| A ~5 h wake outage with games pending | no — inside the 6 h threshold |
| Over 6 h stale **with** games still to settle | **yes** |
| 6+ consecutive syncs that reached nothing | **yes** |
| Never fetched, with games pending | **yes** |

**The first row is the one that took a second pass.** Catching a `hibernate`
503 is not a sleep guard, because Render's router does not turn away a
request for a sleeping instance — it *wakes* it and holds the connection. So
on the healthy path the probe never saw a 503: it booted the instance, read a
`last_espn_ok` that was hours old precisely because the instance had been
asleep, and emailed about the sleep it had just interrupted. Against the gap
table above — 9, 13 and 15 hours — every one of the three would have alerted
every week, and the hourly wakes would have cost roughly 40 instance-hours a
month out of ~177 of headroom. The 503 row survives as the backstop for a
spin-down that is *not* on the schedule.

So the script holds the sleep windows itself and returns without making a
request. It checks the clock rather than relying on its own cron, because
GitHub's drift on scheduled workflows is tens of minutes — a run 46 minutes
late would land inside the gap it was scheduled to avoid. **Change the window
table above and change `SLEEP_GAPS` in `scripts/espn_freshness.py`**; a test
states the table so the mismatch shows up as a failure rather than as a false
alarm three mornings a week.

Three repository variables move the thresholds without a code change:
`ELOGIM_STALE_HOURS` (6 — ESPN silence inside an *awake* window, where /sync
runs every 5-10 minutes, so six hours is a dead sync rather than a slow
patch), `ELOGIM_FAIL_STREAK` (6 — half an hour of total blackout at the live
cadence, an hour at the warm-up one; three was fifteen minutes, which is a
blip, and blips are what teach you to filter an alarm away), and
`ELOGIM_WARMUP_MINUTES` (60).

Two related traps, both recorded where they bite:

- **`last_score_sync` is not a freshness signal.** `_sync_if_stale` writes it
  *before* syncing, as a stampede guard, so it records that an attempt
  started. `last_espn_ok` is the one that means data arrived.
- **Do not send a browser User-Agent to ESPN.** It is the obvious response to
  a 403 and it makes things permanently worse; ESPN's edge serves plain
  clients and blocks the impersonation. The measured table is in
  `elogim/espn.py` and `tests/test_espn_client.py` pins it.

**During the preseason**, replace the whole table with Thu/Fri/Sat/Sun
23:00-23:59 in August: preseason kickoffs cluster in one evening slot.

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
    step d, minutes every 5 (`0,5,10,…,55`).
  - **Timeout** — 30 s, which is the free-tier maximum and cannot be raised.
    Plan around it rather than against it; see *Why the windows open early*.
  - **Notifications** — turn on failure notifications. They catch a request
    that never landed: a sleeping instance, a failed wake, a timeout. They do
    **not** catch a sync that reached nothing, because `/sync` answers 200 in
    that state on purpose — see *The failure that answers 200* above, which is
    what `espn-freshness.yml` exists for.
    **Also turn on the notification for the job being disabled.** cron-job.org
    disables a job automatically after 25 consecutive failures, and a sleeping
    free instance can produce 25 failures in about two hours. That is exactly
    how the Sunday 2026-09-06 slate was lost: the job switched itself off at
    15:05 with the window open until 23:59, and nothing said so. This alert is
    the difference between a five-minute blip and a silently dead afternoon.

**d. Repeat for the rest.** A cron schedule is a cross-product of the days and
the hours you tick, so one job cannot hold a different window on different
days. These eleven are exactly the windows above. Live-scoring windows ping every
5 minutes; warm-up windows, where nothing is at stake yet, every 10:

| Job | Days (UTC) | Hours (UTC) | Every | Pings | Covers |
|---|---|---|---|---|---|
| overnight | Fri, Sat, Sun, Mon, Tue | 00:00-05:59 | 5 min | 72 | TNF, Fri/Sat-night finishes, SNF, MNF |
| weeknight late | Wed, Thu | 00:00-03:59 | 5 min | 48 | Tuesday- and Wednesday-night finishes |
| Sunday warm-up | Sun | 06:00-12:59 | 10 min | 42 | run-up to the London games |
| Sunday live | Sun | 13:00-23:59 | 5 min | 132 | London games, then the Sunday slate |
| morning keep-awake | Thu, Fri, Sat | 04:00-12:59 | 10 min | 54 | holds the instance up through the morning |
| afternoon warm-up | Thu, Fri, Sat | 13:00-15:59 | 10 min | 18 | run-up to the afternoon slates |
| afternoon live | Thu, Fri, Sat | 16:00-23:59 | 5 min | 96 | Thanksgiving, Black Friday, December Saturdays |
| Monday early warm-up 15-16 | Mon | 15:00-16:59 | 10 min | 12 | opens Monday early, because MNF is behind it |
| Monday early warm-up 17-18 | Mon | 17:00-18:59 | 10 min | 12 | the rest of Monday's extra runway |
| weeknight evening warm-up 19-21 | Mon, Tue, Wed | 19:00-21:59 | 10 min | 18 | the evening run-up, and midweek makeups |
| weeknight evening warm-up 22-23 | Mon, Tue, Wed | 22:00-23:59 | 10 min | 12 | the rest of that run-up |

As cron expressions, for a service that takes them (`0` = Sunday):

```
*/5  0-5   * * 0,1,2,5,6
*/5  0-3   * * 3,4
*/10 6-12  * * 0
*/5  13-23 * * 0
*/10 4-12  * * 4,5,6
*/10 13-15 * * 4,5,6
*/5  16-23 * * 4,5,6
*/10 15-16 * * 1
*/10 17-18 * * 1
*/10 19-21 * * 1,2,3
*/10 22-23 * * 1,2,3
```

Only the weekday run-up opens onto a sleeping instance — Monday from 15:00,
Tuesday and Wednesday from 19:00. Every other window is preceded by one that
already has the service awake, so midnight and the morning windows never need
a warm-up of their own. Those hours are deliberately **four** jobs rather than
one — see *Keep a cold-opening window under 25 pings* above.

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
night, a `*/10` schedule fired a median of about **44 minutes** apart and once went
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
  -e SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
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

1. Seed the team ratings from a checkout. For Neon, install with
   `pip install -e ".[postgres]"` and export `DATABASE_URL` in your shell
   (backfill doesn't read `.env`). For SQLite, install with `pip install -e .`
   and export `ELOGIM_DB` pointing at the mounted database file with
   `DATABASE_URL` unset. Then run
   `python -m elogim.backfill`. It replays 538's history and the seasons
   since from nflverse. Without it every team starts at 1500 and the model
   picks the home team every time. (It reads `og/data/`, which the Docker
   image and a plain `pip install .` leave out, so run it from the checkout.)
2. Run the roster command above (on the host, or locally with `DATABASE_URL`
   pointed at your Neon database) to create the first player. Use a
   username that's also listed in `ELOGIM_ADMIN_USERS` so you land with
   admin controls.
3. Open the site and sign in with that name and 4-digit code.
4. Click **Sync ESPN**. One press catches the season up: results for any
   past week that's missing them, the week in progress, and the next
   `SYNC_AHEAD_WEEKS` schedules (two) — the slates people still have picks
   to make on. On a brand-new database it may take a few passes to work
   through the whole backlog; the button counts down the weeks left and
   reloads when it's done. Every week it pulls appears in the week nav, and
   the links at the foot of a slate step between them. Which week the site
   *opens* on is not a setting: it follows the week ESPN names, walking
   forward past any slate that is already final.
5. Add everyone else from the **Players** panel on the main page — each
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

### Guessing protection

A 4-digit code is only 10,000 possibilities, so sign-in is throttled two ways:

- **Per player:** 10 wrong codes lock that name for 15 minutes, and each
  further lockout in a row doubles (30 min, 1 h, 2 h ...) up to 24 hours. A
  correct code, an admin unlock or a code reset clears the streak. A full
  sweep of one name now takes years rather than about a week. A browser that
  player has signed in on with their current code is exempt, so a stranger
  can't lock them out of their own phone; there only the per-address limit
  applies. Resetting the code ends the exemption.
- **Per address:** 20 wrong codes in an hour from one IP, across any names,
  blocks further sign-in attempts from it for the rest of that hour. It is
  held in memory, so a restart clears it; the per-player lockouts are in the
  database and survive. If the app can't see a public address for the
  player (a proxy setting is wrong, so everyone looks like the same internal
  address), it logs a warning once and switches the per-IP limit off rather
  than letting one guesser block the whole family. Fix it with
  `ELOGIM_CLIENT_IP_HEADER` or `ELOGIM_PROXY_HOPS`.

The trade-off: someone who knows a player's name can keep that player locked
out. An admin clears it from the Players panel or with the roster CLI.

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
