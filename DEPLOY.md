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
| `ELOGIM_INVITE_CODE` | Recommended | Shared code required to sign in. Without it, anyone who finds the URL can create a user |
| `ELOGIM_ADMIN_USERS` | Optional | Comma-separated usernames that can advance weeks, add games, and enter manual scores. Unset = everyone can |
| `ELOGIM_SYNC_TOKEN` | Optional | Lets an external cron hit `POST /sync?token=...` without logging in (used by the GitHub Actions workflow) |
| `PORT` / `ELOGIM_HOST` / `ELOGIM_DEBUG` | Optional | Dev-server settings for `python -m elogim.app` only |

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
- When prompted for env vars, paste your Neon string into `DATABASE_URL`,
  and set `ELOGIM_INVITE_CODE` (the code you'll share with friends) and
  `ELOGIM_ADMIN_USERS` (your username). `SECRET_KEY` and `ELOGIM_SYNC_TOKEN`
  are generated automatically.
- Your app is live at `https://<name>.onrender.com`.

**3. Keep scores fresh on game days (GitHub Actions)**

Free-tier apps spin down after 15 idle minutes. Pick **locking never
depends on this** — locks are enforced from kickoff timestamps at request
time — but scores only sync while the app is awake. Two things cover that:

- The app self-heals: any page load syncs scores if they're more than
  10 minutes stale.
- The included workflow (`.github/workflows/sync-ping.yml`) pings the app
  every 15 minutes during NFL game windows, keeping it awake and synced even
  when nobody's watching. To enable it, add one repository secret:
  - **Settings → Secrets and variables → Actions → New repository secret**
  - Name: `ELOGIM_SYNC_URL`
  - Value: `https://<name>.onrender.com/sync?token=<ELOGIM_SYNC_TOKEN>`
    (copy the token from the Render dashboard's environment tab)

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
fly secrets set ELOGIM_INVITE_CODE=your-family-code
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
  -e ELOGIM_INVITE_CODE=your-family-code \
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

1. Open the site, sign in with your username (listed in `ELOGIM_ADMIN_USERS`).
2. Click **Sync ESPN** to pull the current week's real schedule.
3. Share the URL + invite code. Everyone signs in with a name plus a PIN
   they choose on first sign-in (this locks the name to them); picks and
   scores are tracked separately on the leaderboard. Admins can clear a
   forgotten PIN from the sidebar's "Reset a PIN" panel.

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
