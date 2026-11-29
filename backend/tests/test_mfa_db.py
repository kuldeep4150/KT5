"""Two-step sign-in (TOTP + recovery codes) against a real, migrated PostgreSQL."""
# fixtures are imported from test_phase_d_db and named as parameters
# ruff: noqa: F811

from __future__ import annotations

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.core import totp
from app.core.config import get_settings
from app.models import AuditLog, User
from app.services import mfa
from tests.test_phase_d_db import DSN, PW, _email, _h, _login, _register, env  # noqa: F401

pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]


def _code(secret: str, step: int = 0) -> str:
    return totp.code_at(secret, totp.counter_at(time.time()) + step)


def _wrong(secret: str) -> str:
    now = totp.counter_at(time.time())
    valid = {totp.code_at(secret, now + d) for d in range(-2, 3)}
    return next(c for c in ("000000", "111111", "222222", "333333", "444444", "555555") if c not in valid)


async def _login_raw(c, email, code=None, password=PW):
    body = {"email": email, "password": password}
    if code is not None:
        body["code"] = code
    return await c.post("/api/v1/auth/login", json=body)


async def _enrol(c, email=None) -> tuple[str, str, list[str], dict]:
    """A user with two-step sign-in on. The enabling code is the PREVIOUS step's, so the
    current one is still unused."""
    email = email or _email()
    await _register(c, email)
    tokens = await _login(c, email)
    r = await c.post("/api/v1/auth/mfa/setup", json={"password": PW}, headers=_h(tokens))
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    r = await c.post("/api/v1/auth/mfa/enable",
                     json={"code": _code(secret, -1), "refresh_token": tokens["refresh_token"]}, headers=_h(tokens))
    assert r.status_code == 200, r.text
    return email, secret, r.json()["recovery_codes"], tokens


async def _user(sm, email) -> User:
    async with sm() as s:
        return await s.scalar(select(User).where(User.email == email))


async def test_setup_alone_changes_nothing_and_stores_the_key_encrypted(env):
    c, sm = env
    email = _email()
    await _register(c, email)
    tokens = await _login(c, email)
    r = await c.post("/api/v1/auth/mfa/setup", json={"password": PW}, headers=_h(tokens))
    secret = r.json()["secret"]
    assert r.json()["uri"].startswith("otpauth://totp/KT5:") and f"secret={secret}" in r.json()["uri"]
    user = await _user(sm, email)
    assert user.mfa_secret_enc and secret not in user.mfa_secret_enc and user.mfa_enabled_at is None
    assert (await _login_raw(c, email)).status_code == 200  # not on until a code is confirmed
    assert (await c.get("/api/v1/auth/me", headers=_h(tokens))).json()["mfa_enabled"] is False


async def test_setup_needs_the_password_again(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    tokens = await _login(c, email)
    r = await c.post("/api/v1/auth/mfa/setup", json={"password": "not-my-password"}, headers=_h(tokens))
    assert r.status_code == 403 and r.json()["error"] == "INVALID_PASSWORD"


async def test_enable_rejects_a_wrong_code_then_turns_on_with_recovery_codes(env):
    c, sm = env
    email = _email()
    await _register(c, email)
    tokens = await _login(c, email)
    secret = (await c.post("/api/v1/auth/mfa/setup", json={"password": PW}, headers=_h(tokens))).json()["secret"]
    r = await c.post("/api/v1/auth/mfa/enable", json={"code": _wrong(secret)}, headers=_h(tokens))
    assert r.status_code == 400 and r.json()["error"] == "MFA_INVALID"
    r = await c.post("/api/v1/auth/mfa/enable", json={"code": _code(secret)}, headers=_h(tokens))
    codes = r.json()["recovery_codes"]
    assert len(codes) == 10 == len(set(codes))
    user = await _user(sm, email)
    assert user.mfa_enabled_at is not None
    assert not any(code in str(user.mfa_recovery_hashes) for code in codes)  # only hashes are stored
    assert (await c.get("/api/v1/auth/me", headers=_h(tokens))).json()["mfa_enabled"] is True


async def test_enabling_ends_the_other_sessions_but_keeps_this_one(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    other, mine = await _login(c, email), await _login(c, email)
    secret = (await c.post("/api/v1/auth/mfa/setup", json={"password": PW}, headers=_h(mine))).json()["secret"]
    await c.post("/api/v1/auth/mfa/enable", json={"code": _code(secret), "refresh_token": mine["refresh_token"]},
                 headers=_h(mine))
    r = await c.post("/api/v1/auth/refresh", json={"refresh_token": other["refresh_token"]})
    assert r.status_code == 401
    r = await c.post("/api/v1/auth/refresh", json={"refresh_token": mine["refresh_token"]})
    assert r.status_code == 200, r.text


async def test_login_needs_the_second_step(env):
    c, _ = env
    email, secret, _, _ = await _enrol(c)
    r = await _login_raw(c, email)
    assert r.status_code == 401 and r.json()["error"] == "MFA_REQUIRED" and "access_token" not in r.json()
    r = await _login_raw(c, email, _wrong(secret))
    assert r.status_code == 401 and r.json()["error"] == "MFA_INVALID"
    r = await _login_raw(c, email, _code(secret))
    assert r.status_code == 200 and r.json()["access_token"]


async def test_a_wrong_password_never_reveals_that_two_step_is_on(env):
    c, _ = env
    email, secret, _, _ = await _enrol(c)
    for code in (None, _code(secret)):
        r = await _login_raw(c, email, code, password="not-my-password")
        assert r.status_code == 401 and r.json()["error"] == "INVALID_CREDENTIALS"


async def test_a_code_works_only_once(env):
    c, _ = env
    email, secret, _, _ = await _enrol(c)
    code = _code(secret)
    assert (await _login_raw(c, email, code)).status_code == 200
    r = await _login_raw(c, email, code)
    assert r.status_code == 401 and r.json()["error"] == "MFA_INVALID"
    assert (await _login_raw(c, email, _code(secret, -1))).status_code == 401  # nor an older one


async def test_the_same_code_sent_in_parallel_signs_in_once(env):
    c, _ = env
    email, secret, _, _ = await _enrol(c)
    code = _code(secret)
    results = await asyncio.gather(*(_login_raw(c, email, code) for _ in range(4)))
    assert sorted(r.status_code for r in results) == [200, 401, 401, 401]


async def test_a_recovery_code_works_once_however_it_is_typed(env):
    c, sm = env
    email, _, codes, _ = await _enrol(c)
    typed = codes[0].upper().replace("-", " ")
    assert (await _login_raw(c, email, typed)).status_code == 200
    r = await _login_raw(c, email, codes[0])
    assert r.status_code == 401 and r.json()["error"] == "MFA_INVALID"
    assert len((await _user(sm, email)).mfa_recovery_hashes) == 9


async def test_five_wrong_codes_lock_the_second_step_even_for_the_right_one(env):
    c, sm = env
    email, secret, _, _ = await _enrol(c)
    for _ in range(mfa.MAX_FAILURES):
        assert (await _login_raw(c, email, _wrong(secret))).status_code == 401
    r = await _login_raw(c, email, _code(secret))
    assert r.status_code == 429 and r.json()["error"] == "MFA_LOCKED" and int(r.headers["retry-after"]) > 0
    uid = (await _user(sm, email)).id
    async with sm() as s:
        actions = (await s.scalars(select(AuditLog.action).where(AuditLog.entity_id == str(uid)))).all()
    assert actions.count("auth.mfa_failed") == mfa.MAX_FAILURES
    async with sm() as s, s.begin():  # the lock expires
        await s.execute(update(User).where(User.id == uid)
                        .values(mfa_locked_until=datetime.now(UTC) - timedelta(seconds=1)))
    assert (await _login_raw(c, email, _code(secret))).status_code == 200
    assert (await _user(sm, email)).mfa_failures == 0


async def test_disable_needs_password_and_code(env):
    c, sm = env
    email, secret, _, tokens = await _enrol(c)
    r = await c.post("/api/v1/auth/mfa/disable", json={"password": "nope-nope-nope", "code": _code(secret)},
                     headers=_h(tokens))
    assert r.status_code == 403
    r = await c.post("/api/v1/auth/mfa/disable", json={"password": PW, "code": _wrong(secret)}, headers=_h(tokens))
    assert r.status_code == 400 and (await _user(sm, email)).mfa_failures == 1  # the failure is recorded
    r = await c.post("/api/v1/auth/mfa/disable", json={"password": PW, "code": _code(secret)}, headers=_h(tokens))
    assert r.status_code == 204, r.text
    user = await _user(sm, email)
    assert (user.mfa_secret_enc, user.mfa_enabled_at, user.mfa_recovery_hashes) == (None, None, None)
    assert (await _login_raw(c, email)).status_code == 200


async def test_setup_cannot_replace_the_key_while_on(env):
    c, _ = env
    _, _, _, tokens = await _enrol(c)
    r = await c.post("/api/v1/auth/mfa/setup", json={"password": PW}, headers=_h(tokens))
    assert r.status_code == 409 and r.json()["error"] == "MFA_ALREADY_ENABLED"


async def test_without_the_encryption_key_sign_in_fails_closed(env, monkeypatch):
    c, _ = env
    email, secret, _, _ = await _enrol(c)
    other = _email()
    await _register(c, other)
    monkeypatch.setattr(get_settings(), "env", "prod")
    monkeypatch.setattr(get_settings(), "mfa_key", None)
    r = await _login_raw(c, email, _code(secret))
    assert r.status_code == 503 and r.json()["error"] == "MFA_UNAVAILABLE"
    assert (await _login_raw(c, other)).status_code == 200  # users without it are unaffected


async def test_operator_reset_turns_it_off_and_ends_sessions(env):
    c, sm = env
    email, _, _, tokens = await _enrol(c)
    async with sm() as s, s.begin():
        await mfa.reset(s, email=email.upper())
    assert (await _user(sm, email)).mfa_enabled_at is None
    assert (await c.post("/api/v1/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).status_code == 401
    uid = (await _user(sm, email)).id
    async with sm() as s:
        row = await s.scalar(select(AuditLog).where(AuditLog.action == "auth.mfa_reset",
                                                    AuditLog.entity_id == str(uid)))
    assert row is not None and isinstance(uid, uuid.UUID)
