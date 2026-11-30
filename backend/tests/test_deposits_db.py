"""USDT deposits on real PostgreSQL: who may do what, and that money is credited exactly once."""

from __future__ import annotations

import asyncio
import base64
import os
import secrets
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import fakeredis
import httpx
import pytest
from sqlalchemy import delete, select, update

from app.api.market import MarketServices
from app.core import totp
from app.core.config import get_settings
from app.core.secretbox import seal
from app.core.security import create_access_token
from app.main import create_app
from app.market.hub import MarketDataHub
from app.models import AuditLog, DepositRequest, DepositWallet, TradingAccount, User
from app.models.enums import AccountType, UserRole
from tests.test_engine_db import env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal
TRON = "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t"
EVM = "0x5aAeb6053F3E94C9b9A09f33669435E7Ef1BeAed"


@pytest.fixture
async def api(env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("KT5_MFA_KEY", "unit-test-two-step-key-" + "x" * 32)
    get_settings.cache_clear()

    async def wipe():
        async with env.sm() as s, s.begin():
            await s.execute(delete(DepositRequest))
            await s.execute(delete(DepositWallet))

    await wipe()
    market = MarketServices(cache=env.cache, pricing=lambda: env.table, prices=env.engine.prices,
                            hub=MarketDataHub(env.cache, lambda: env.table), default_group="STANDARD-USD",
                            rates=env.engine.rates, display_rates=env.engine.display_rates)
    app = create_app(market, sessionmaker=env.sm, redis=fakeredis.FakeAsyncRedis())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c
    await wipe()
    get_settings.cache_clear()


def _auth(user: User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role)[0]}"}


async def _client(env, kind=AccountType.STANDARD):  # noqa: F811
    login = await env.account(kind, deposit="0")
    async with env.sm() as s:
        user = await s.get(User, (await s.get(TradingAccount, login)).user_id)
    return login, user, _auth(user)


async def _staff(env, role=UserRole.SUPERADMIN, two_step=True):  # noqa: F811
    _, user, _ = await _client(env)
    secret = totp.new_secret()
    async with env.sm() as s, s.begin():
        row = await s.get(User, user.id)
        row.role = role
        if two_step:
            row.mfa_secret_enc = seal(secret, get_settings().mfa_encryption_key)
            row.mfa_enabled_at = datetime.now(UTC)
    async with env.sm() as s:
        user = await s.get(User, user.id)
    return user, _auth(user), secret


def _code(secret: str) -> str:
    return totp.code_at(secret, totp.counter_at(time.time()))


async def _wallet(api, auth, secret, network="TRC20", address=TRON, **extra):
    body = {"address": address, "min_amount": "10", "code": _code(secret), **extra}
    return await api.put(f"/api/v1/admin/wallets/{network}", headers=auth, json=body)


async def _report(api, auth, login, tx=None, amount="50", network="TRC20", address=TRON):
    return await api.post(f"/api/v1/accounts/{login}/deposits", headers=auth, json={
        "network": network, "amount": amount, "tx_hash": tx or secrets.token_hex(32), "address": address})


async def test_only_a_superadmin_with_two_step_and_a_code_sets_a_wallet(env, api):  # noqa: F811
    _, admin_auth, admin_secret = await _staff(env, UserRole.ADMIN)
    assert (await _wallet(api, admin_auth, admin_secret)).status_code == 403
    _, plain, secret = await _staff(env, two_step=False)
    assert (await _wallet(api, plain, secret)).json()["error"] == "TWO_STEP_REQUIRED"
    _, auth, secret = await _staff(env)
    wrong = await api.put("/api/v1/admin/wallets/TRC20", headers=auth,
                          json={"address": TRON, "min_amount": "10", "code": "000000x"})
    assert wrong.json()["error"] == "MFA_INVALID"
    assert (await _wallet(api, auth, secret, address=TRON[:-1] + "u")).json()["error"] == "INVALID_ADDRESS"
    _, _, client = await _client(env)
    assert (await _wallet(api, client, secret)).status_code == 403
    assert (await api.get("/api/v1/deposits/wallets", headers=client)).json() == []
    assert (await _wallet(api, auth, secret)).status_code == 200
    assert (await api.get("/api/v1/deposits/wallets", headers=client)).json() == [
        {"network": "TRC20", "address": TRON, "qr": None, "min_amount": "10.00"}]
    async with env.sm() as s:
        row = await s.scalar(select(AuditLog).where(AuditLog.action == "wallet.set").order_by(AuditLog.id.desc()))
    assert row.after["address"] == TRON


async def test_a_qr_picture_stays_with_its_own_address(env, api):  # noqa: F811
    _, auth, secret = await _staff(env)
    png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 40).decode()
    for bad in ("data:image/svg+xml;base64,PHN2Zz4=", "https://example.com/qr.png", "data:image/png;base64,aGVsbG8="):
        assert (await _wallet(api, auth, secret, qr=bad)).json()["error"] == "INVALID_PICTURE", bad
    assert (await _wallet(api, auth, secret, qr=png)).json()["qr"] == png

    async def again(**extra):  # a fresh code each time: one works only once
        async with env.sm() as s, s.begin():
            await s.execute(update(User).where(User.mfa_enabled_at.is_not(None)).values(mfa_last_counter=None))
        return (await _wallet(api, auth, secret, **extra)).json()["qr"]

    assert await again() == png  # same address, nothing said: kept
    assert await again(address="TLa2f6VPqDgRE67v1736s7bJ8Ray5wYjU7") is None  # new address: old picture gone
    assert await again(address="TLa2f6VPqDgRE67v1736s7bJ8Ray5wYjU7", qr=png) == png
    assert await again(address="TLa2f6VPqDgRE67v1736s7bJ8Ray5wYjU7", qr="") is None


async def test_reporting_moves_no_money_and_is_checked(env, api):  # noqa: F811
    _, auth, secret = await _staff(env)
    await _wallet(api, auth, secret)
    login, _, client = await _client(env)
    other_login, _, other = await _client(env)
    tx = secrets.token_hex(32)
    assert (await _report(api, client, login, tx)).status_code == 201
    assert await env.balance(login) == D("0")
    assert (await _report(api, other, other_login, tx.upper())).json()["error"] == "ALREADY_REPORTED"
    assert (await _report(api, other, login)).status_code == 404  # someone else's account
    assert (await _report(api, client, login, amount="9.99")).json()["error"] == "BELOW_MINIMUM"
    assert (await _report(api, client, login, "xyz" * 22)).json()["error"] == "INVALID_TRANSACTION_ID"
    assert (await _report(api, client, login, network="BEP20", address=EVM)).json()["error"] == "NETWORK_UNAVAILABLE"
    assert (await api.get("/api/v1/deposits", headers=other)).json() == []
    for _ in range(4):
        assert (await _report(api, client, login)).status_code == 201
    assert (await _report(api, client, login)).json()["error"] == "TOO_MANY_PENDING"


async def test_approval_credits_once_the_amount_that_arrived(env, api):  # noqa: F811
    _, auth, secret = await _staff(env)
    await _wallet(api, auth, secret)
    login, _, client = await _client(env, AccountType.CENT)
    deposit = (await _report(api, client, login)).json()["id"]
    url = f"/api/v1/admin/deposits/{deposit}/approve"
    body = {"amount": "49.5", "comment": "checked on the explorer"}
    assert (await api.post(url, headers=client, json=body)).status_code == 403
    first, second = await asyncio.gather(api.post(url, headers=auth, json=body), api.post(url, headers=auth, json=body))
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    assert await env.balance(login) == D("4950.00")  # cent account: 100 USC per USDT
    reject = await api.post(f"/api/v1/admin/deposits/{deposit}/reject", headers=auth, json={"comment": "late"})
    assert reject.json()["error"] == "ALREADY_DECIDED"
    notes = (await api.get("/api/v1/notifications", headers=client)).json()
    assert [(n["kind"], n["title"]) for n in notes] == [("FUNDS", "Deposit of 49.50 USDT added")]


async def test_staff_cannot_approve_their_own_and_a_rejected_id_may_return(env, api):  # noqa: F811
    staff, auth, secret = await _staff(env)
    await _wallet(api, auth, secret)
    async with env.sm() as s:
        own = await s.scalar(select(TradingAccount.login).where(TradingAccount.user_id == staff.id))
    mine = (await _report(api, auth, own)).json()["id"]
    r = await api.post(f"/api/v1/admin/deposits/{mine}/approve", headers=auth,
                       json={"amount": "50", "comment": "mine"})
    assert r.json()["error"] == "SELF_DEALING"
    login, _, client = await _client(env)
    tx = uuid.uuid4().hex * 2
    first = (await _report(api, client, login, tx)).json()["id"]
    await api.post(f"/api/v1/admin/deposits/{first}/reject", headers=auth, json={"comment": "wrong amount"})
    assert await env.balance(login) == D("0")
    assert (await _report(api, client, login, tx)).status_code == 201
    rows = (await api.get("/api/v1/admin/deposits?state=REJECTED", headers=auth)).json()
    assert [(x["id"], x["comment"], x["address_is_current"]) for x in rows] == [(first, "wrong amount", True)]
