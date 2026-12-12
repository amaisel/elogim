"""Per-IP limit on wrong sign-in codes.

The per-account lockout in data.authenticate stops one name being guessed
quickly, but not a guesser who spreads attempts across many names (a
player's name is not much of a secret among friends). This caps wrong codes from one address, whichever
names they were aimed at.

It lives in memory. That is enough here: the app runs as one gunicorn worker
(see wsgi.py), and a restart that clears the counts still leaves the
per-account lockout, which is stored in the database, fully in force.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

MAX_FAILURES = 20
WINDOW_SECONDS = 60 * 60

_lock = threading.Lock()
_failures: dict[str, deque[float]] = defaultdict(deque)


def _prune(q: deque[float], now: float) -> None:
    while q and now - q[0] >= WINDOW_SECONDS:
        q.popleft()


def is_blocked(ip: str | None, now: float | None = None) -> bool:
    """None means the address is unknown: never blocked, so a misread proxy
    setup cannot turn one guesser into a lockout for everyone."""
    if ip is None:
        return False
    now = time.monotonic() if now is None else now
    with _lock:
        q = _failures.get(ip)
        if not q:
            return False
        _prune(q, now)
        if not q:
            del _failures[ip]
            return False
        return len(q) >= MAX_FAILURES


def record_failure(ip: str | None, now: float | None = None) -> None:
    if ip is None:
        return
    now = time.monotonic() if now is None else now
    with _lock:
        q = _failures[ip]
        _prune(q, now)
        q.append(now)


def reset() -> None:
    """Forget every address. For tests."""
    with _lock:
        _failures.clear()
