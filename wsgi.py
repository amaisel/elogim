"""Production WSGI entrypoint.

Run with a single gunicorn worker so the APScheduler score poller runs
exactly once (use threads for concurrency):

    gunicorn -w 1 --threads 8 -b 0.0.0.0:8080 wsgi:app

It refuses to start without SECRET_KEY. app.py would otherwise sign sessions
with the published dev key, so anyone could forge one for any player, and a
SQLite deploy would also count as local: every player an admin when
ELOGIM_ADMIN_USERS is unset, and cookies not marked Secure.
"""

import os
import sys

if not os.environ.get("SECRET_KEY"):
    sys.exit(
        "SECRET_KEY is not set. Refusing to serve with the public dev key. "
        'Generate one with: python3 -c "import secrets; print(secrets.token_hex(32))"'
    )

from elogim.app import app
from elogim.data import init_db
from elogim.tasks import start_scheduler

init_db()
start_scheduler()
