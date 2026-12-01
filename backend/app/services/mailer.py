"""Outgoing email through Brevo's web API (free hosting blocks the ordinary mail ports).

The key lives only in the web server's settings (KT5_EMAIL_API_KEY). Who the mail comes from, and
whether new clients are asked for a code, is set in the back office; until then the server settings
decide. Only confirmation codes and the back office's test are sent. Neither the key nor a message
body is ever logged outside development."""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import EmailSetting

log = logging.getLogger(__name__)
URL = "https://api.brevo.com/v3/smtp/email"


@dataclass(frozen=True, slots=True)
class Sender:
    email: str | None
    name: str
    codes_on: bool
    source: str  # "back office", "server" or "none"


def has_key() -> bool:
    key = get_settings().email_api_key
    return bool(key and key.get_secret_value())


async def sender(s: AsyncSession) -> Sender:
    row = await s.get(EmailSetting, 1)
    if row is not None:
        return Sender(row.from_email, row.from_name, row.codes_on, "back office")
    st = get_settings()
    return Sender(st.email_from, st.email_from_name, bool(st.email_from), "server" if st.email_from else "none")


async def codes_required(s: AsyncSession) -> bool:
    """Whether a new user must confirm a code sent to their email address."""
    st = get_settings()
    if st.env == "dev" and st.email_log_codes:
        return True
    if not has_key():
        return False
    chosen = await sender(s)
    return bool(chosen.email) and chosen.codes_on


def _post(key: str, payload: dict) -> None:
    request = urllib.request.Request(URL, data=json.dumps(payload).encode(), method="POST", headers={
        "api-key": key, "content-type": "application/json", "accept": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 - fixed https address
        response.read()


async def deliver(to: str, subject: str, text: str, chosen: Sender) -> str | None:
    """None when the message was accepted for delivery, otherwise why it was not."""
    st = get_settings()
    if st.env == "dev" and st.email_log_codes:
        log.warning("development email to %s: %s | %s", to, subject, text)
        return None
    if not has_key():
        return "the email service key is not set on the web server"
    if not chosen.email:
        return "no sender address is set"
    payload = {"sender": {"email": chosen.email, "name": chosen.name}, "to": [{"email": to}],
               "subject": subject, "textContent": text}
    try:
        await asyncio.to_thread(_post, st.email_api_key.get_secret_value(), payload)
    except urllib.error.HTTPError as exc:
        body = exc.read(500).decode(errors="replace")
        log.error("email service refused a message: HTTP %s %s", exc.code, body)
        try:
            said = str(json.loads(body).get("message", ""))
        except (ValueError, AttributeError):
            said = ""
        return f"the email service answered {exc.code}{': ' + said if said else ''}"[:300]
    except Exception:
        log.exception("email service unreachable")
        return "the email service could not be reached"
    return None


async def send(to: str, subject: str, text: str, chosen: Sender) -> bool:
    return await deliver(to, subject, text, chosen) is None
