"""The poller must run in the process that serves requests.

Render's default GUNICORN_CMD_ARGS carries --preload, so wsgi.py starts the
scheduler in the gunicorn master and the worker is forked from it. Threads do
not survive a fork: the poller stayed in the master, the worker never saw it
confirm the scoreboard, and no cron ping ever rested -- Neon stayed awake for
every hour the cron windows held the app up.
"""

import os
import threading

import pytest

import elogim.tasks as tasks


def _poller_thread_alive() -> bool:
    return tasks._started and any(
        t.is_alive() and t is tasks.scheduler._thread for t in threading.enumerate()
    )


def _in_child(report) -> int:
    """Fork, run report() in the child, and return its one-byte answer.

    The child always leaves through os._exit: a child that raised would
    otherwise carry on running the rest of the suite alongside the parent.
    """
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        answer = 255
        try:
            os.close(read)
            answer = report()
        finally:
            os.write(write, bytes([answer]))
            os._exit(0)
    os.close(write)
    answer = os.read(read, 1)
    os.waitpid(pid, 0)
    os.close(read)
    assert answer != b"\xff", "the child raised"
    return answer[0]


@pytest.fixture
def poller(monkeypatch):
    monkeypatch.setattr(tasks, "poll_scores", lambda: None)
    monkeypatch.setattr(tasks, "_took_over", False)
    tasks.start_scheduler()
    yield
    tasks.stop_scheduler()


def test_the_poller_moves_to_the_forked_worker(poller):
    assert _poller_thread_alive()

    assert _in_child(_poller_thread_alive) == 1, "the forked worker has no running poller"
    assert not _poller_thread_alive(), "the master kept a poller of its own"


def test_a_respawned_worker_gets_a_poller_too(poller):
    """gunicorn forks a new worker after a crash or --max-requests."""
    _in_child(_poller_thread_alive)

    assert _in_child(_poller_thread_alive) == 1


def test_a_worker_keeps_its_poller_when_it_forks(poller):
    """Only master to worker. A fork of the worker's own must not carry the
    poller off to a short-lived child and leave the worker without one."""

    def worker():
        grandchild_has_one = _in_child(_poller_thread_alive)
        return (grandchild_has_one << 1) | _poller_thread_alive()

    assert _in_child(worker) == 0b01


def test_a_stopped_poller_stays_stopped_across_a_fork(monkeypatch):
    monkeypatch.setattr(tasks, "_took_over", False)
    tasks.start_scheduler()
    tasks.stop_scheduler()

    assert _in_child(lambda: int(tasks._started)) == 0
