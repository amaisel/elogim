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
| `ELOGIM_SYNC_TOKEN` | Optional | Lets an external cron hit `POST /sync?token=...` without logging in (used by the GitHub Actions workflow) |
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

**3. Keep scores fresh on game days (GitHub Actions)**

Free-tier apps spin down after 15 idle minutes. Pick **locking never
depends on this** — locks are enforced from kickoff timestamps at request
time — but scores only sync while the app is awake. Two things cover that:

- The app self-heals: any page load syncs scores if they're more than
  10 minutes stale.
- The included workflow (`.github/workflows/sync-ping.yml`) pings the app
  every 10 minutes during game windows — including the August preseason —
  keeping it awake and synced even when nobody's watching.

  **It does nothing until you add the repository secret below.** Without it
  the job runs, finds no URL, prints "skipping", and exits — so
  `ELOGIM_SYNC_TOKEN` on Render is inert on its own.

  - **Settings → Secrets and variables → Actions → New repository secret**
  - Name: `ELOGIM_SYNC_URL`
  - Value: `https://<name>.onrender.com/sync?token=<ELOGIM_SYNC_TOKEN>`
    (copy the token from the Render dashboard's environment tab)

  Or from a terminal, which avoids the token touching a browser field:

  ```bash
  gh secret set ELOGIM_SYNC_URL
  # paste: https://<name>.onrender.com/sync?token=<token>
  ```

  Two caveats. GitHub's scheduled runs are best-effort and can be delayed by
  5-15 minutes under load, so treat this as "usually warm", not a guarantee.
  And GitHub disables scheduled workflows in a repository after 60 days with
  no commits — push something, or hit **Run workflow** manually, to re-arm it.

The only visible free-tier tradeoff: the first visit after idle takes
~30-60 s while Render wakes the service. On game days the ping workflow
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
