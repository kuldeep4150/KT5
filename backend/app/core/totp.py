"""Time-based one-time codes (RFC 6238: HMAC-SHA1, 6 digits, 30 s), as authenticator apps use them."""

from __future__ import annotations

import base64
import hmac
import secrets
import struct
from urllib.parse import quote

PERIOD_S = 30
DIGITS = 6
DRIFT_STEPS = 1  # accept the neighbouring codes: phone clocks and slow typing


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def counter_at(at: float) -> int:
    return int(at // PERIOD_S)


def code_at(secret: str, counter: int) -> str:
    digest = hmac.digest(base64.b32decode(secret), struct.pack(">Q", counter), "sha1")
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def matching_counter(secret: str, code: str, at: float) -> int | None:
    """The time step `code` belongs to, if it is one of the currently acceptable ones.
    The caller must refuse a step it has already accepted (codes are single use)."""
    if len(code) != DIGITS or not (code.isascii() and code.isdigit()):
        return None
    now = counter_at(at)
    found = None
    for step in range(now - DRIFT_STEPS, now + DRIFT_STEPS + 1):  # always check all: constant work
        if hmac.compare_digest(code_at(secret, step), code):
            found = step
    return found


def provisioning_uri(secret: str, account: str, issuer: str = "Pred X") -> str:
    return (f"otpauth://totp/{issuer}:{quote(account, safe='')}?secret={secret}&issuer={issuer}"
            f"&digits={DIGITS}&period={PERIOD_S}")
