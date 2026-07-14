# Deploying elogim

The app is a single Flask process with SQLite — cheap and simple to host.
The only requirements are a **persistent disk** for the database and a
**single always-on instance** (so the ESPN score poller runs and picks lock
on time).

## Configuration (environment variables)

| Variable | Required | Purpose |
|---|---|---|
| `SECRET_KEY` | **Yes, in production** | Signs session cookies. Generate with `python3 -c "import secrets; print(secrets.token_hex(32))"` |
| `ELOGIM_DB` | Recommended | Path to the SQLite file (default: inside the package dir). Point at a persistent volume, e.g. `/data/elogim.db` |
| `ELOGIM_INVITE_CODE` | Recommended | Shared code required to sign in. Without it, anyone who finds the URL can create a user |
| `ELOGIM_ADMIN_USERS` | Optional | Comma-separated usernames that can advance weeks, add games, and enter manual scores. Unset = everyone can |
| `PORT` / `ELOGIM_HOST` / `ELOGIM_DEBUG` | Optional | Dev-server settings for `python -m elogim.app` only |

## Option A: Fly.io (recommended, ~free)

One-time setup — requires [flyctl](https://fly.io/docs/flyctl/install/) and a Fly account:

```bash
fly launch --no-deploy --copy-config   # accept the existing fly.toml; pick your own app name
fly volumes create elogim_data --size 1
fly secrets set SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_hex(32))")
fly secrets set ELOGIM_INVITE_CODE=your-family-code
fly secrets set ELOGIM_ADMIN_USERS=yourname
fly deploy
```

Your app is now at `https://<app-name>.fly.dev`. Share the URL and the invite
code. Subsequent deploys are just `fly deploy`.

If you renamed the app during `fly launch`, make sure the `app = "..."` line
in `fly.toml` matches.

## Option B: any Docker host (Railway, a VPS, a home server)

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

Put a TLS proxy (Caddy, nginx, or your platform's built-in) in front for HTTPS.

## Option C: bare metal / local network

```bash
pip install . gunicorn
SECRET_KEY=<random hex> ELOGIM_DB=/var/lib/elogim/elogim.db \
  gunicorn -w 1 --threads 8 -b 0.0.0.0:8080 wsgi:app
```

> **Important:** always run with `-w 1` (one worker). The background score
> poller (APScheduler) starts per-process; multiple workers would poll and
> apply Elo updates concurrently. One worker with threads easily handles a
> friends-and-family user count.

## First boot

1. Open the site, sign in with your username (listed in `ELOGIM_ADMIN_USERS`).
2. Click **Sync ESPN** to pull the current week's real schedule.
3. Share the URL + invite code. Everyone signs in with just a name — no
   passwords — and their picks and scores are tracked separately on the
   leaderboard.

## Backups

Everything lives in one SQLite file. To back up on Fly:

```bash
fly ssh console -C "sqlite3 /data/elogim.db '.backup /data/backup.db'"
fly ssh sftp get /data/backup.db ./elogim-backup.db
```
