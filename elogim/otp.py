"""Email one-time codes for sign-in.

With SMTP_PASSWORD unset the digits go to the server log, which is how
local play and the test suite stay free of a mailbox. Production sets
SMTP_USERNAME (the Gmail/iCloud address) and SMTP_PASSWORD (an app
password); then the same code is emailed instead of logged.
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


def deliver_code(email: str, code: str) -> None:
    """Send `code` to `email`, or log it when SMTP is not configured."""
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
    msg.set_content(f"Your N4L code is {code}. It expires in 10 minutes.")

    try:
        with smtplib.SMTP(_smtp_host(username), 587, timeout=15) as smtp:
            smtp.starttls()
            smtp.login(username, password)
            smtp.send_message(msg)
    except (OSError, smtplib.SMTPException) as e:
        log.error("SMTP send failed: %s", e)
        log.info("sign-in code for %s: %s", email, code)
        raise ValueError("Could not send the email. Try again in a moment.") from e
