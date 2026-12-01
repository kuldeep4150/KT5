"""Outgoing email through Brevo's web API (free hosting blocks the ordinary mail ports).

Only the confirmation code is sent. Neither the key nor a message body is ever logged outside
development."""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request

from app.core.config import get_settings

log = logging.getLogger(__name__)
URL = "https://api.brevo.com/v3/smtp/email"


def _post(key: str, payload: dict) -> None:
    request = urllib.request.Request(URL, data=json.dumps(payload).encode(), method="POST", headers={
        "api-key": key, "content-type": "application/json", "accept": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 - fixed https address
        response.read()


async def send(to: str, subject: str, text: str) -> bool:
    """True when the message was accepted for delivery."""
    st = get_settings()
    if st.env == "dev" and st.email_log_codes:
        log.warning("development email to %s: %s | %s", to, subject, text)
        return True
    if not st.email_api_key or not st.email_from:
        return False
    payload = {"sender": {"email": st.email_from, "name": st.email_from_name}, "to": [{"email": to}],
               "subject": subject, "textContent": text}
    try:
        await asyncio.to_thread(_post, st.email_api_key.get_secret_value(), payload)
    except urllib.error.HTTPError as exc:
        log.error("email service refused a message: HTTP %s %s", exc.code, exc.read(300).decode(errors="replace"))
        return False
    except Exception:
        log.exception("email service unreachable")
        return False
    return True
