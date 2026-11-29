"""Encrypts small secrets stored in the database (Fernet: AES-128-CBC + HMAC-SHA256).

The key is derived from KT5_MFA_KEY, a long random value kept outside the database, so a
database copy alone doesn't reveal anyone's authenticator key."""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken


class SecretBoxError(Exception):
    pass


def _box(key: str) -> Fernet:
    # KT5_MFA_KEY is high-entropy random text, so a plain hash is a sound derivation
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"kt5-secretbox:" + key.encode()).digest()))


def seal(text: str, key: str) -> str:
    return _box(key).encrypt(text.encode()).decode()


def open_secret(sealed: str, key: str) -> str:
    try:
        return _box(key).decrypt(sealed.encode()).decode()
    except (InvalidToken, ValueError):
        raise SecretBoxError("cannot decrypt: wrong key or damaged value") from None
