"""The poller must run in the process that serves requests.

Render's default GUNICORN_CMD_ARGS carries --preload, so wsgi.py starts the
scheduler in the gunicorn master and the worker is forked from it. Threads do
not survive a fork: the poller stayed in the master, the worker never saw it
confirm the scoreboard, and no cron ping ever rested -- Neon stayed awake for
every hour the cron windows held the app up.
"""

import os
import threading

import elogim.tasks as tasks


def _poller_thread_alive() -> bool:
    return tasks._started and any(
        t.is_alive() and t is tasks.scheduler._thread for t in threading.enumerate()
    )


def test_the_poller_moves_to_the_forked_worker(monkeypatch):
    monkeypatch.setattr(tasks, "poll_scores", lambda: None)
    tasks.start_scheduler()
    try:
        assert _poller_thread_alive()
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:  # the worker
            os.close(read)
            os.write(write, b"1" if _poller_thread_alive() else b"0")
            os._exit(0)
        os.close(write)
        in_child = os.read(read, 1)
        os.waitpid(pid, 0)
        os.close(read)

        assert in_child == b"1", "the forked worker has no running poller"
        assert not _poller_thread_alive(), "the master kept a poller of its own"
    finally:
        tasks.stop_scheduler()


def test_a_stopped_poller_stays_stopped_across_a_fork():
    tasks.start_scheduler()
    tasks.stop_scheduler()
    pid = os.fork()
    if pid == 0:
        os._exit(1 if tasks._started else 0)
    _, status = os.waitpid(pid, 0)
    assert os.waitstatus_to_exitcode(status) == 0
