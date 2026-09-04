"""Sign-in codes go out over SMTP when an app password is set.

Without SMTP_PASSWORD the digits are logged, which is how local play and
the rest of the suite stay free of a mailbox.
"""

import logging
import smtplib

import pytest

from elogim import otp


class _FakeSMTP:
    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.started_tls = False
        self.user = None
        self.password = None
        self.message = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        self.started_tls = True

    def login(self, user, password):
        self.user = user
        self.password = password

    def send_message(self, msg):
        self.message = msg


@pytest.fixture
def smtp(monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SMTP_FROM", raising=False)
    box = []

    def factory(*args, **kwargs):
        client = _FakeSMTP(*args, **kwargs)
        box.append(client)
        return client

    monkeypatch.setattr(smtplib, "SMTP", factory)
    return box


def test_deliver_code_logs_when_smtp_is_unset(monkeypatch, caplog):
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    caplog.set_level(logging.INFO)

    otp.deliver_code("player@example.test", "123456")

    assert "sign-in code for player@example.test: 123456" in caplog.text


def test_gmail_sends_the_code_over_smtp(monkeypatch, smtp):
    monkeypatch.setenv("SMTP_USERNAME", "n4l@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "abcd efgh ijkl mnop")

    otp.deliver_code("player@example.test", "654321")

    assert smtp, "expected an SMTP connection"
    client = smtp[0]
    assert client.host == "smtp.gmail.com"
    assert client.port == 587
    assert client.started_tls
    assert client.user == "n4l@gmail.com"
    assert client.password == "abcdefghijklmnop"
    assert client.message["To"] == "player@example.test"
    assert "n4l@gmail.com" in client.message["From"]
    assert "654321" in client.message.get_content()


def test_deliver_code_requires_username_when_password_is_set(monkeypatch):
    monkeypatch.setenv("SMTP_PASSWORD", "abcdefghijklmnop")
    monkeypatch.delenv("SMTP_USERNAME", raising=False)

    with pytest.raises(ValueError, match="SMTP_USERNAME"):
        otp.deliver_code("player@example.test", "111111")


def test_smtp_auth_failure_is_a_user_facing_error(monkeypatch, smtp):
    monkeypatch.setenv("SMTP_USERNAME", "n4l@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "wrong")

    def boom(self, user, password):
        raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    monkeypatch.setattr(_FakeSMTP, "login", boom)

    with pytest.raises(ValueError, match="Could not send"):
        otp.deliver_code("player@example.test", "111111")


def test_a_failed_send_still_logs_the_code(monkeypatch, smtp, caplog):
    monkeypatch.setenv("SMTP_USERNAME", "n4l@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "wrong")
    caplog.set_level(logging.INFO)

    def boom(self, user, password):
        raise smtplib.SMTPAuthenticationError(535, b"bad credentials")

    monkeypatch.setattr(_FakeSMTP, "login", boom)

    with pytest.raises(ValueError, match="Could not send"):
        otp.deliver_code("player@example.test", "111111")

    assert "sign-in code for player@example.test: 111111" in caplog.text


class _FakeResponse:
    def __init__(self, status_code=201, text="{}", headers=None, cookies=None):
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}
        self.cookies = cookies or {}


def test_brevo_sends_the_code_over_https(monkeypatch, smtp):
    monkeypatch.setenv("BREVO_API_KEY", "xkeysib-test")
    monkeypatch.setenv("BREVO_FROM", "n4l@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "should-not-be-used")
    posted = []

    def fake_post(url, headers=None, json=None, timeout=None):
        posted.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return _FakeResponse()

    monkeypatch.setattr("requests.post", fake_post)

    otp.deliver_code("player@example.test", "654321")

    assert not smtp
    assert posted[0]["url"] == "https://api.brevo.com/v3/smtp/email"
    assert posted[0]["headers"]["api-key"] == "xkeysib-test"
    assert posted[0]["json"]["sender"]["email"] == "n4l@gmail.com"
    assert posted[0]["json"]["to"] == [{"email": "player@example.test"}]
    assert "654321" in posted[0]["json"]["textContent"]


def test_brevo_failure_still_logs_the_code(monkeypatch, caplog):
    monkeypatch.setenv("BREVO_API_KEY", "xkeysib-test")
    monkeypatch.setenv("BREVO_FROM", "n4l@gmail.com")
    caplog.set_level(logging.INFO)

    def fake_post(url, headers=None, json=None, timeout=None):
        return _FakeResponse(status_code=401, text="unauthorized")

    monkeypatch.setattr("requests.post", fake_post)

    with pytest.raises(ValueError, match="Could not send"):
        otp.deliver_code("player@example.test", "111111")

    assert "sign-in code for player@example.test: 111111" in caplog.text


def test_gmail_webhook_is_used_before_brevo(monkeypatch, smtp):
    monkeypatch.setenv("GMAIL_WEBHOOK_URL", "https://script.google.com/macros/s/abc/exec")
    monkeypatch.setenv("GMAIL_WEBHOOK_SECRET", "hook-secret")
    monkeypatch.setenv("BREVO_API_KEY", "xkeysib-test")
    posted = []

    def fake_post(url, json=None, data=None, timeout=None, allow_redirects=True, **kwargs):
        posted.append({"url": url, "json": json, "data": data, "allow_redirects": allow_redirects})
        return _FakeResponse(status_code=200, text="ok")

    monkeypatch.setattr("requests.post", fake_post)

    otp.deliver_code("player@example.test", "654321")

    assert not smtp
    assert posted[0]["url"] == "https://script.google.com/macros/s/abc/exec"
    assert posted[0]["json"] is None
    assert posted[0]["data"]["to"] == "player@example.test"
    assert posted[0]["data"]["secret"] == "hook-secret"
    assert posted[0]["data"]["subject"] == "Your N4L code is 654321"
    assert "654321" in posted[0]["data"]["body"]
    assert all("brevo.com" not in p["url"] for p in posted)


def test_gmail_webhook_follows_apps_script_redirect(monkeypatch):
    """Apps Script runs doPost on the first POST; the 302 must be a GET."""
    monkeypatch.setenv("GMAIL_WEBHOOK_URL", "https://script.google.com/macros/s/abc/exec")
    monkeypatch.setenv("GMAIL_WEBHOOK_SECRET", "hook-secret")
    calls = []

    def fake_post(url, json=None, data=None, timeout=None, allow_redirects=True, **kwargs):
        calls.append(("POST", url))
        return _FakeResponse(
            status_code=302,
            headers={"Location": "https://script.googleusercontent.com/macros/echo"},
        )

    def fake_get(url, timeout=None, allow_redirects=True, **kwargs):
        calls.append(("GET", url))
        return _FakeResponse(status_code=200, text="ok")

    monkeypatch.setattr("requests.post", fake_post)
    monkeypatch.setattr("requests.get", fake_get)

    otp.deliver_code("player@example.test", "654321")

    assert calls == [
        ("POST", "https://script.google.com/macros/s/abc/exec"),
        ("GET", "https://script.googleusercontent.com/macros/echo"),
    ]


def test_gmail_webhook_rejects_an_html_success_page(monkeypatch, caplog):
    """A Render homepage 200 must not count as a sent email."""
    monkeypatch.setenv("GMAIL_WEBHOOK_URL", "https://example.onrender.com/")
    monkeypatch.setenv("GMAIL_WEBHOOK_SECRET", "hook-secret")
    caplog.set_level(logging.INFO)

    def fake_post(url, json=None, data=None, timeout=None, allow_redirects=True, **kwargs):
        return _FakeResponse(status_code=200, text="<!DOCTYPE html><title>N4L</title>")

    monkeypatch.setattr("requests.post", fake_post)

    with pytest.raises(ValueError, match="Could not send"):
        otp.deliver_code("player@example.test", "111111")

    assert "sign-in code for player@example.test: 111111" in caplog.text
