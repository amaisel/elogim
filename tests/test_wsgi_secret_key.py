"""The production entrypoint must refuse to run without SECRET_KEY.

Without it, app.py falls back to "dev-only-insecure-key" -- a string anyone
can read in this public repo -- and signs sessions with it. On a SQLite deploy
(Fly, plain Docker) nothing else marks the process as production either, so it
would also count as "local": every player an admin when ELOGIM_ADMIN_USERS is
unset, and cookies not marked Secure. wsgi.py is only ever run by gunicorn on
a deploy, so it fails closed; `python -m elogim.app` keeps zero-config play.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _import_wsgi(tmp_path, **env_overrides):
    env = {k: v for k, v in os.environ.items() if k not in ("SECRET_KEY", "DATABASE_URL")}
    env.update(ELOGIM_DB=str(tmp_path / "w.db"), **env_overrides)
    return subprocess.run(
        [sys.executable, "-c", "import wsgi"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_wsgi_refuses_to_start_without_secret_key(tmp_path):
    result = _import_wsgi(tmp_path)
    assert result.returncode != 0
    assert "SECRET_KEY" in result.stderr


def test_wsgi_starts_with_secret_key(tmp_path):
    result = _import_wsgi(tmp_path, SECRET_KEY="x" * 64)
    assert result.returncode == 0, result.stderr
