"""Production WSGI entrypoint.

Run with a single gunicorn worker so the APScheduler score poller runs
exactly once (use threads for concurrency):

    gunicorn -w 1 --threads 8 -b 0.0.0.0:8080 wsgi:app
"""

from elogim.app import app
from elogim.data import init_db
from elogim.tasks import start_scheduler

init_db()
start_scheduler()
