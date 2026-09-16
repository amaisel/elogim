"""What the ESPN client sends, and what it does when it gets nothing.

Two behaviours are pinned here, both of which were wrong in ways that looked
like success.

The first is the User-Agent. A 403 from an API invites sending a browser
string, and doing that to ESPN makes things strictly worse: their edge serves
plain clients and blocks the impersonation, so the change converts an
intermittent failure into a total one. That is recorded in elogim/espn.py and
guarded below, because it is the kind of thing a future reader "fixes".

The second is what a failed fetch returns. It used to return None, which
fetch_week turned into [], which sync_week reported as a successful sync of
zero games -- so an ESPN outage and a quiet week were the same event as far
as anything watching could tell.
"""

import pytest
import requests

import elogim.espn as espn


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload if payload is not None else {"events": []}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error")

    def json(self):
        return self._payload


@pytest.fixture
def sent(monkeypatch):
    """Capture the outgoing request without making one."""
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append({"url": url, "params": params, "headers": headers or {}})
        return _Resp()

    monkeypatch.setattr(espn.requests, "get", fake_get)
    return calls


def test_a_user_agent_is_sent_at_all(sent):
    espn.fetch_week(2026, 1)
    assert sent[0]["headers"].get("User-Agent")


def test_the_user_agent_is_not_a_browser(sent):
    """ESPN's edge blocks browser impersonation on this endpoint -- see the
    measured table in elogim/espn.py. Anything claiming to be Mozilla,
    Chrome, Safari or WebKit gets 403s in production."""
    espn.fetch_week(2026, 1)
    ua = sent[0]["headers"]["User-Agent"]
    for banned in ("Mozilla", "Chrome", "Safari", "WebKit", "AppleWebKit", "Gecko"):
        assert banned.lower() not in ua.lower(), (
            f"User-Agent claims to be a browser ({banned!r}); ESPN answers 403 "
            "to those. See elogim/espn.py."
        )


def test_the_user_agent_identifies_the_app(sent):
    espn.fetch_week(2026, 1)
    assert "elogim" in sent[0]["headers"]["User-Agent"].lower()


def test_the_user_agent_is_overridable(monkeypatch):
    """So a block can be worked around without a code change."""
    monkeypatch.setenv("ELOGIM_ESPN_USER_AGENT", "something-else/9")
    import importlib

    reloaded = importlib.reload(espn)
    try:
        assert reloaded.USER_AGENT == "something-else/9"
    finally:
        monkeypatch.delenv("ELOGIM_ESPN_USER_AGENT", raising=False)
        importlib.reload(espn)


def test_an_unreachable_espn_raises_rather_than_returning_empty(monkeypatch):
    """The whole point: not knowing must not look like knowing there is
    nothing."""
    monkeypatch.setattr(espn, "RETRY_DELAY", 0)
    monkeypatch.setattr(
        espn.requests, "get",
        lambda *a, **k: _Resp(status=403, payload={}),
    )
    with pytest.raises(espn.EspnUnavailable):
        espn.fetch_week(2026, 1)


def test_an_empty_slate_is_still_an_empty_list(monkeypatch):
    """ESPN answering "no games that week" is a fact, not a failure."""
    monkeypatch.setattr(
        espn.requests, "get",
        lambda *a, **k: _Resp(status=200, payload={"events": []}),
    )
    assert espn.fetch_week(2026, 1) == []


def test_it_retries_before_giving_up(monkeypatch):
    monkeypatch.setattr(espn, "RETRY_DELAY", 0)
    attempts = []

    def flaky(*a, **k):
        attempts.append(1)
        if len(attempts) < espn.MAX_RETRIES:
            return _Resp(status=503, payload={})
        return _Resp(status=200, payload={"events": []})

    monkeypatch.setattr(espn.requests, "get", flaky)
    assert espn.fetch_week(2026, 1) == []
    assert len(attempts) == espn.MAX_RETRIES


def test_the_current_week_is_never_invented(monkeypatch):
    """get_current_nfl_week used to answer (this calendar year, 1, 2) when
    ESPN was down. Callers write that back with set_current_season_week, which
    has no monotonicity guard, so an outage in week 10 repointed the whole app
    at week 1 -- and the calendar year is the wrong season from January until
    the following September."""
    monkeypatch.setattr(espn, "RETRY_DELAY", 0)
    monkeypatch.setattr(
        espn.requests, "get",
        lambda *a, **k: _Resp(status=403, payload={}),
    )
    with pytest.raises(espn.EspnUnavailable):
        espn.get_current_nfl_week()


def test_a_200_that_is_not_json_is_a_failed_fetch(monkeypatch):
    """An edge block page can arrive as 200 text/html: raise_for_status is
    happy and .json() is not. That must still be EspnUnavailable, or it
    escapes past every caller that handles one."""
    monkeypatch.setattr(espn, "RETRY_DELAY", 0)

    class _Html:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    monkeypatch.setattr(espn.requests, "get", lambda *a, **k: _Html())
    with pytest.raises(espn.EspnUnavailable):
        espn.fetch_week(2026, 1)
