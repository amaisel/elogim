"""Email one-time codes for sign-in.

On Render's free tier, outbound SMTP is blocked, so production sends
through Brevo's HTTPS API (BREVO_API_KEY). Locally, with no key, the
digits go to the server log — or out over Gmail SMTP if SMTP_PASSWORD
is set and the host allows it.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import smtplib
from datetime import timedelta
from email.message import EmailMessage

from werkzeug.security import check_password_hash, generate_password_hash

log = logging.getLogger(__name__)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
OTP_TTL = timedelta(minutes=10)
MAX_OTP_TRIES = 5
_GMAIL_DOMAINS = {"gmail.com", "googlemail.com"}
_ICLOUD_DOMAINS = {"icloud.com", "me.com", "mac.com"}
_CODE_BODY = "Your N4L code is {code}. It expires in 10 minutes."


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def valid_email(email: str) -> bool:
    return bool(EMAIL_RE.match(normalize_email(email)))


def generate_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_code(code: str) -> str:
    return generate_password_hash(code)


def check_code(digest: str | None, code: str) -> bool:
    return bool(digest) and check_password_hash(digest, code or "")


def _smtp_host(username: str) -> str:
    explicit = os.environ.get("SMTP_HOST", "").strip()
    if explicit:
        return explicit
    domain = username.rsplit("@", 1)[-1].lower()
    if domain in _GMAIL_DOMAINS:
        return "smtp.gmail.com"
    if domain in _ICLOUD_DOMAINS:
        return "smtp.mail.me.com"
    raise ValueError("SMTP_HOST is not set.")


def _sender_email() -> str:
    return (
        os.environ.get("BREVO_FROM", "").strip()
        or os.environ.get("SMTP_USERNAME", "").strip()
    )


def _send_failed(email: str, code: str, why: str) -> None:
    log.error("%s", why)
    log.info("sign-in code for %s: %s", email, code)
    raise ValueError("Could not send the email. Try again in a moment.")


def _send_brevo(email: str, code: str, api_key: str) -> None:
    sender = _sender_email()
    if not sender:
        raise ValueError("BREVO_FROM is not set.")

    import requests

    body = _CODE_BODY.format(code=code)
    try:
        resp = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={
                "api-key": api_key,
                "accept": "application/json",
                "content-type": "application/json",
            },
            json={
                "sender": {"name": "N4L", "email": sender},
                "to": [{"email": email}],
                "subject": "Your N4L sign-in code",
                "textContent": body,
                "htmlContent": f"<p>{body}</p>",
            },
            timeout=15,
        )
    except OSError as e:
        _send_failed(email, code, f"Brevo send failed: {e}")
        return
    if resp.status_code >= 400:
        _send_failed(email, code, f"Brevo send failed: {resp.status_code} {resp.text}")


def deliver_code(email: str, code: str) -> None:
    """Send `code` to `email`, or log it when no mail path is configured."""
    api_key = os.environ.get("BREVO_API_KEY", "").strip()
    if api_key:
        _send_brevo(email, code, api_key)
        return

    password = os.environ.get("SMTP_PASSWORD", "").replace(" ", "")
    if not password:
        log.info("sign-in code for %s: %s", email, code)
        return

    username = os.environ.get("SMTP_USERNAME", "").strip()
    if not username:
        raise ValueError("SMTP_USERNAME is not set.")

    sender = os.environ.get("SMTP_FROM", "").strip() or username
    msg = EmailMessage()
    msg["Subject"] = "Your N4L sign-in code"
    msg["From"] = f"N4L <{sender}>" if "<" not in sender else sender
    msg["To"] = email
    msg.set_content(_CODE_BODY.format(code=code))

    try:
        with smtplib.SMTP(_smtp_host(username), 587, timeout=15) as smtp:
            smtp.starttls()
            smtp.login(username, password)
            smtp.send_message(msg)
    except (OSError, smtplib.SMTPException) as e:
        _send_failed(email, code, f"SMTP send failed: {e}")
