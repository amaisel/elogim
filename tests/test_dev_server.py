"""`python -m elogim.app`, the README's way to try the app locally.

Debug mode used to be on by default: the Werkzeug debugger runs code typed
into the browser, and a phone-first app invites ELOGIM_HOST=0.0.0.0 to try it
on a phone. And the scheduler check read app.debug before app.run had set it,
so with the reloader on, both the reloader parent and the child started a
score poller.
"""

import pytest

import elogim.app as app_module
import elogim.tasks as tasks


@pytest.fixture
def run_main(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module, "init_db", lambda: None)
    started, runs = [], []
    monkeypatch.setattr(tasks, "start_scheduler", lambda: started.append(1))
    monkeypatch.setattr(app_module.app, "run", lambda **kw: runs.append(kw))

    def go(**env):
        for key in ("ELOGIM_DEBUG", "WERKZEUG_RUN_MAIN"):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        started.clear()
        runs.clear()
        app_module.main()
        return runs[0], len(started)

    return go


def test_debug_is_off_by_default(run_main):
    run_kwargs, pollers = run_main()
    assert run_kwargs["debug"] is False
    assert pollers == 1


def test_debug_reloader_parent_starts_no_poller(run_main):
    run_kwargs, pollers = run_main(ELOGIM_DEBUG="1")
    assert run_kwargs["debug"] is True
    assert pollers == 0


def test_debug_reloader_child_starts_the_poller(run_main):
    _, pollers = run_main(ELOGIM_DEBUG="1", WERKZEUG_RUN_MAIN="true")
    assert pollers == 1
