import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import get_settings
from app.core.security import (
    TokenError,
    burn_password_check,
    create_access_token,
    decode_access_token,
    hash_password,
    hash_refresh_token,
    needs_rehash,
    new_refresh_token,
    verify_password,
)

UID = uuid.uuid4()


# ------------------------------------------------------------------ passwords
def test_password_hash_is_argon2id_and_verifies():
    h = hash_password("correct horse battery")
    assert h.startswith("$argon2id$") and "correct horse" not in h
    assert verify_password(h, "correct horse battery")
    assert not verify_password(h, "correct horse batterY")
    assert not needs_rehash(h)


def test_same_password_hashes_differently():
    assert hash_password("same-password-1") != hash_password("same-password-1")  # salted


def test_garbage_hash_never_verifies_or_raises():
    assert verify_password("not-a-hash", "x") is False
    assert needs_rehash("not-a-hash") is True


def test_burn_check_costs_about_as_much_as_a_real_check():
    h = hash_password("timing-check-pw")
    t0 = time.perf_counter()
    verify_password(h, "wrong-password!")
    real = time.perf_counter() - t0
    burn_password_check("warm-up-the-dummy-hash")
    t0 = time.perf_counter()
    burn_password_check("wrong-password!")
    dummy = time.perf_counter() - t0
    assert dummy > real * 0.3  # same algorithm and cost: unknown email isn't instantly faster


async def test_password_checks_do_not_block_the_event_loop():
    """Argon2 on the event loop froze it ~440 ms for 10 logins (stalling price fan-out)."""
    import asyncio

    from app.core.security import hash_password_async, verify_password_async

    h = await hash_password_async("loop-check-password")
    gaps: list[float] = []
    stop = False

    async def heartbeat():
        last = time.perf_counter()
        while not stop:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    hb = asyncio.create_task(heartbeat())
    results = await asyncio.gather(*[verify_password_async(h, "wrong-password!") for _ in range(10)])
    stop = True
    await hb
    assert results == [False] * 10
    assert max(gaps) < 0.06, f"event loop stalled {max(gaps) * 1000:.0f} ms"


# ------------------------------------------------------------------ access tokens
def test_access_token_roundtrip():
    tok, ttl = create_access_token(UID, "CLIENT")
    c = decode_access_token(tok)
    assert c.user_id == UID and c.role == "CLIENT" and ttl == get_settings().jwt_access_ttl_seconds


def test_expired_token_rejected():
    tok, _ = create_access_token(UID, "CLIENT", now=datetime.now(UTC) - timedelta(hours=1))
    with pytest.raises(TokenError, match="expired"):
        decode_access_token(tok)


def test_tampered_token_rejected():
    tok, _ = create_access_token(UID, "CLIENT")
    header, payload, sig = tok.split(".")
    forged = jwt.encode({**jwt.decode(tok, options={"verify_signature": False}), "role": "SUPERADMIN"},
                        "attacker-secret", algorithm="HS256").split(".")[1]
    with pytest.raises(TokenError):
        decode_access_token(f"{header}.{forged}.{sig}")


def test_token_signed_with_other_secret_rejected():
    claims = {"sub": str(UID), "role": "SUPERADMIN", "typ": "access", "iss": "kt5",
              "iat": int(time.time()), "exp": int(time.time()) + 600}
    with pytest.raises(TokenError):
        decode_access_token(jwt.encode(claims, "not-the-server-secret", algorithm="HS256"))


def test_alg_none_rejected():
    claims = {"sub": str(UID), "role": "SUPERADMIN", "typ": "access", "iss": "kt5",
              "iat": int(time.time()), "exp": int(time.time()) + 600}
    with pytest.raises(TokenError):
        decode_access_token(jwt.encode(claims, None, algorithm="none"))


@pytest.mark.parametrize("override", [{"typ": "refresh"}, {"iss": "someone-else"}, {"sub": "not-a-uuid"}])
def test_wrong_type_issuer_or_subject_rejected(override):
    st = get_settings()
    claims = {"sub": str(UID), "role": "CLIENT", "typ": "access", "iss": st.jwt_issuer,
              "iat": int(time.time()), "exp": int(time.time()) + 600, **override}
    with pytest.raises(TokenError):
        decode_access_token(jwt.encode(claims, st.jwt_secret, algorithm="HS256"))


def test_missing_expiry_rejected():
    st = get_settings()
    claims = {"sub": str(UID), "role": "CLIENT", "typ": "access", "iss": st.jwt_issuer, "iat": int(time.time())}
    with pytest.raises(TokenError):
        decode_access_token(jwt.encode(claims, st.jwt_secret, algorithm="HS256"))


# ------------------------------------------------------------------ refresh tokens
def test_refresh_tokens_are_random_and_stored_only_as_sha256():
    a, b = new_refresh_token(), new_refresh_token()
    assert a != b and a.startswith("kt5r_") and len(a) > 40
    h = hash_refresh_token(a)
    assert len(h) == 64 and a not in h and h == hash_refresh_token(a)
