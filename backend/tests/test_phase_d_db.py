"""Phase D flows against a real, migrated PostgreSQL.

    KT5_TEST_DATABASE_URL=postgresql://kt5:kt5@localhost:5432/kt5 pytest -m db

Uses unique emails per test; rows are not cleaned up (audit_log is append-only by design).
"""

from __future__ import annotations

import asyncio
import os
import uuid

import fakeredis
import httpx
import pytest
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.market import make_authorizer
from app.core.security import hash_refresh_token
from app.main import create_app
from app.market.cache import QuoteCache
from app.market.hub import MarketDataHub
from app.market.pricing import PricingTable, SymbolPricing
from app.models import AuditLog, LedgerAccount, RefreshToken, User
from app.models.enums import UserRole
from tests.market_fakes import FakeWS, tick_msg

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
PW = "correct-horse-battery-1"


def _async_url(dsn: str) -> str:
    return dsn.replace("postgresql://", "postgresql+asyncpg://", 1) if dsn.startswith("postgresql://") else dsn


@pytest.fixture
async def env():
    engine = create_async_engine(_async_url(DSN or ""))
    sm = async_sessionmaker(engine, expire_on_commit=False)
    app = create_app(sessionmaker=sm, redis=fakeredis.FakeAsyncRedis())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c, sm
    await engine.dispose()


def _email() -> str:
    return f"u-{uuid.uuid4().hex[:12]}@example.com"


async def _register(c, email=None, password=PW) -> dict:
    r = await c.post("/api/v1/auth/register", json={"email": email or _email(), "password": password,
                                                    "phone": "+919800000000", "full_name": "Test User", "country": "gb"})
    assert r.status_code == 201, r.text
    return r.json()


async def _login(c, email, password=PW) -> dict:
    r = await c.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def _h(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _make_role(sm, user_id: str, role: UserRole) -> None:
    async with sm() as s, s.begin():
        await s.execute(update(User).where(User.id == uuid.UUID(user_id)).values(role=role))


# ------------------------------------------------------------------ auth
async def test_register_normalizes_email_and_rejects_duplicates(env):
    c, _ = env
    email = _email()
    u = await _register(c, email.upper())
    assert u["email"] == email and u["role"] == "CLIENT" and u["status"] == "ACTIVE" and u["country"] == "GB"
    r = await c.post("/api/v1/auth/register", json={"email": email, "password": PW, "phone": "+919800000000", "full_name": "X"})
    assert r.status_code == 409 and r.json()["error"] == "EMAIL_TAKEN"


async def test_login_me_and_uniform_failures(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    tokens = await _login(c, email.upper())
    me = await c.get("/api/v1/auth/me", headers=_h(tokens))
    assert me.status_code == 200 and me.json()["email"] == email and me.json()["last_login_at"]
    wrong = await c.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password-9"})
    unknown = await c.post("/api/v1/auth/login", json={"email": _email(), "password": "wrong-password-9"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()  # no user enumeration


async def test_refresh_rotates_and_reuse_revokes_the_whole_family(env):
    c, sm = env
    email = _email()
    await _register(c, email)
    t1 = await _login(c, email)
    r = await c.post("/api/v1/auth/refresh", json={"refresh_token": t1["refresh_token"]})
    assert r.status_code == 200
    t2 = r.json()
    assert t2["refresh_token"] != t1["refresh_token"] and t2["access_token"] != t1["access_token"]

    # replaying the rotated token = theft signal
    reuse = await c.post("/api/v1/auth/refresh", json={"refresh_token": t1["refresh_token"]})
    assert reuse.status_code == 401 and reuse.json()["error"] == "REFRESH_TOKEN_REUSED"
    # ...and the revocation was COMMITTED despite the error: the newest token is dead too
    after = await c.post("/api/v1/auth/refresh", json={"refresh_token": t2["refresh_token"]})
    assert after.status_code == 401
    async with sm() as s:
        row = await s.scalar(select(RefreshToken)
                             .where(RefreshToken.token_hash == hash_refresh_token(t2["refresh_token"])))
        assert row.revoked_at is not None
        reuse_audit = await s.scalar(select(AuditLog).where(AuditLog.action == "auth.refresh_reuse",
                                                            AuditLog.actor_user_id == row.user_id))
        assert reuse_audit is not None


async def test_logout_revokes_session(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    t = await _login(c, email)
    assert (await c.post("/api/v1/auth/logout", json={"refresh_token": t["refresh_token"]})).status_code == 204
    assert (await c.post("/api/v1/auth/refresh", json={"refresh_token": t["refresh_token"]})).status_code == 401
    # idempotent
    assert (await c.post("/api/v1/auth/logout", json={"refresh_token": t["refresh_token"]})).status_code == 204


async def test_failed_logins_are_throttled(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    codes = [(await c.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password-9"}))
             .status_code for _ in range(11)]
    assert codes[:10] == [401] * 10 and codes[10] == 429
    # even the right password is refused while blocked
    assert (await c.post("/api/v1/auth/login", json={"email": email, "password": PW})).status_code == 429


async def test_parallel_guessing_is_capped_at_the_limit(env):
    """Before the fix, 30 parallel guesses were ALL checked (limit 10)."""
    c, _ = env
    email = _email()
    await _register(c, email)
    rs = await asyncio.gather(*[c.post("/api/v1/auth/login", json={"email": email, "password": f"guess-{i:04d}-xx"})
                                for i in range(30)])
    codes = [r.status_code for r in rs]
    assert codes.count(401) == 10 and codes.count(429) == 20


async def test_correct_password_resets_the_failure_count(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    for _ in range(9):
        await c.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password-9"})
    await _login(c, email)  # success clears the 9 failures
    codes = [(await c.post("/api/v1/auth/login", json={"email": email, "password": "wrong-password-9"})).status_code
             for _ in range(10)]
    assert codes == [401] * 10


async def test_purge_deletes_only_expired_refresh_tokens(env):
    from datetime import UTC, datetime, timedelta

    from app.services.auth import purge_refresh_tokens

    c, sm = env
    email = _email()
    u = await _register(c, email)
    t = await _login(c, email)
    await c.post("/api/v1/auth/refresh", json={"refresh_token": t["refresh_token"]})  # 1 revoked + 1 live row
    uid = uuid.UUID(u["id"])
    async with sm() as s, s.begin():
        old_family = uuid.uuid4()
        s.add(RefreshToken(user_id=uid, family_id=old_family, token_hash=uuid.uuid4().hex * 2,
                           issued_at=datetime.now(UTC) - timedelta(days=40),
                           expires_at=datetime.now(UTC) - timedelta(days=10)))
    async with sm() as s, s.begin():
        assert await purge_refresh_tokens(s) >= 1
    async with sm() as s:
        rows = (await s.scalars(select(RefreshToken).where(RefreshToken.user_id == uid))).all()
    assert len(rows) == 2 and all(r.family_id != old_family for r in rows)  # revoked-but-unexpired kept


# ------------------------------------------------------------------ accounts
async def test_open_standard_and_cent_accounts_with_ledger_rows(env):
    c, sm = env
    email = _email()
    await _register(c, email)
    t = await _login(c, email)
    std = await c.post("/api/v1/accounts", json={"account_type": "STANDARD"}, headers=_h(t))
    cent = await c.post("/api/v1/accounts", json={"account_type": "CENT", "leverage": 500}, headers=_h(t))
    assert std.status_code == cent.status_code == 201, (std.text, cent.text)
    s_, c_ = std.json(), cent.json()
    assert (s_["currency"], s_["group"], s_["leverage"], s_["balance"]) == ("USD", "STANDARD-USD", 100, "0.00")
    assert (c_["currency"], c_["group"], c_["leverage"]) == ("USC", "CENT-USC", 500)
    assert s_["login"] >= 1_000_001

    async with sm() as s:
        rows = (await s.scalars(select(LedgerAccount)
                                .where(LedgerAccount.trading_account_login == c_["login"]))).all()
        assert {(r.purpose.value, r.currency.value, r.kind.value) for r in rows} == {
            ("CLIENT_BALANCE", "USC", "LIABILITY"), ("CLIENT_CREDIT", "USC", "LIABILITY")}
        drift = await s.execute(text("SELECT count(*) FROM v_account_balance_drift WHERE login = :l"),
                                {"l": c_["login"]})
        assert drift.scalar() == 0

    listed = await c.get("/api/v1/accounts", headers=_h(t))
    assert [a["login"] for a in listed.json()] == [s_["login"], c_["login"]]


async def test_leverage_above_group_max_rejected(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    t = await _login(c, email)
    r = await c.post("/api/v1/accounts", json={"account_type": "STANDARD", "leverage": 501}, headers=_h(t))
    assert r.status_code == 422 and r.json()["error"] == "INVALID_LEVERAGE"


async def test_other_users_account_is_not_found(env):
    c, _ = env
    a, b = _email(), _email()
    await _register(c, a)
    await _register(c, b)
    ta, tb = await _login(c, a), await _login(c, b)
    login = (await c.post("/api/v1/accounts", json={"account_type": "STANDARD"}, headers=_h(ta))).json()["login"]
    r = await c.get(f"/api/v1/accounts/{login}", headers=_h(tb))
    assert r.status_code == 404 and r.json()["error"] == "ACCOUNT_NOT_FOUND"


async def test_account_limit_holds_under_concurrent_requests(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    t = await _login(c, email)
    rs = await asyncio.gather(*[c.post("/api/v1/accounts", json={"account_type": "CENT"}, headers=_h(t))
                                for _ in range(14)])
    codes = sorted(r.status_code for r in rs)
    assert codes.count(201) == 10 and codes.count(409) == 4  # user-row lock serializes the cap check


# ------------------------------------------------------------------ admin CRM
async def _staff(c, sm, role: UserRole) -> tuple[dict, dict]:
    email = _email()
    u = await _register(c, email)
    await _make_role(sm, u["id"], role)
    return u, await _login(c, email)


async def test_clients_cannot_use_admin_endpoints(env):
    c, _ = env
    email = _email()
    await _register(c, email)
    t = await _login(c, email)
    r = await c.get("/api/v1/admin/users", headers=_h(t))
    assert r.status_code == 403 and r.json()["error"] == "FORBIDDEN"


async def test_dealer_can_read_but_not_write(env):
    c, sm = env
    _, dealer = await _staff(c, sm, UserRole.DEALER)
    target = await _register(c)
    assert (await c.get(f"/api/v1/admin/users/{target['id']}", headers=_h(dealer))).status_code == 200
    r = await c.patch(f"/api/v1/admin/users/{target['id']}", json={"kyc_status": "APPROVED"}, headers=_h(dealer))
    assert r.status_code == 403


async def test_suspension_takes_effect_immediately_and_is_audited(env):
    c, sm = env
    admin_u, admin = await _staff(c, sm, UserRole.ADMIN)
    email = _email()
    victim = await _register(c, email)
    vt = await _login(c, email)
    r = await c.patch(f"/api/v1/admin/users/{victim['id']}", json={"status": "SUSPENDED"}, headers=_h(admin))
    assert r.status_code == 200 and r.json()["status"] == "SUSPENDED"
    # the still-unexpired access token stops working, and the session can't be refreshed
    assert (await c.get("/api/v1/auth/me", headers=_h(vt))).status_code == 401
    assert (await c.post("/api/v1/auth/refresh", json={"refresh_token": vt["refresh_token"]})).status_code == 401
    assert (await c.post("/api/v1/auth/login", json={"email": email, "password": PW})).status_code == 403
    async with sm() as s:
        row = await s.scalar(select(AuditLog).where(AuditLog.action == "user.update",
                                                    AuditLog.entity_id == victim["id"]))
        assert row.actor_user_id == uuid.UUID(admin_u["id"])
        assert row.before == {"status": "ACTIVE"} and row.after == {"status": "SUSPENDED"}


async def test_privilege_rules(env):
    c, sm = env
    admin_u, admin = await _staff(c, sm, UserRole.ADMIN)
    _, superadmin = await _staff(c, sm, UserRole.SUPERADMIN)
    client = await _register(c)
    # an ADMIN can't mint admins, can't touch admins, can't change their own role/status
    r = await c.patch(f"/api/v1/admin/users/{client['id']}", json={"role": "ADMIN"}, headers=_h(admin))
    assert r.status_code == 403
    r = await c.patch(f"/api/v1/admin/users/{admin_u['id']}", json={"status": "SUSPENDED"}, headers=_h(admin))
    assert r.status_code == 403
    # ...but can manage clients' non-privileged roles
    r = await c.patch(f"/api/v1/admin/users/{client['id']}", json={"role": "DEALER"}, headers=_h(admin))
    assert r.status_code == 200 and r.json()["role"] == "DEALER"
    # a SUPERADMIN can grant ADMIN
    r = await c.patch(f"/api/v1/admin/users/{client['id']}", json={"role": "ADMIN"}, headers=_h(superadmin))
    assert r.status_code == 200 and r.json()["role"] == "ADMIN"


async def test_admin_account_patch_validates_leverage_and_audits(env):
    c, sm = env
    _, admin = await _staff(c, sm, UserRole.ADMIN)
    email = _email()
    await _register(c, email)
    t = await _login(c, email)
    login = (await c.post("/api/v1/accounts", json={"account_type": "STANDARD"}, headers=_h(t))).json()["login"]
    bad = await c.patch(f"/api/v1/admin/accounts/{login}", json={"leverage": 999}, headers=_h(admin))
    assert bad.status_code == 422
    ok = await c.patch(f"/api/v1/admin/accounts/{login}", json={"leverage": 200, "trade_allowed": False},
                       headers=_h(admin))
    assert ok.status_code == 200 and ok.json()["leverage"] == 200 and ok.json()["trade_allowed"] is False
    async with sm() as s:
        row = await s.scalar(select(AuditLog).where(AuditLog.action == "account.update",
                                                    AuditLog.entity_id == str(login)))
        assert row.before == {"leverage": 100, "trade_allowed": True}


async def test_admin_search_escapes_wildcards(env):
    c, sm = env
    _, admin = await _staff(c, sm, UserRole.ADMIN)
    r = await c.get("/api/v1/admin/users", params={"q": "%"}, headers=_h(admin))
    assert r.status_code == 200 and r.json()["total"] == 0  # '%' matched literally, not "everything"


# ------------------------------------------------------------------ WebSocket auth with the real authorizer
async def test_ws_auth_prices_with_the_callers_own_account_group(env):
    c, sm = env
    email = _email()
    await _register(c, email)
    t = await _login(c, email)
    cent_login = (await c.post("/api/v1/accounts", json={"account_type": "CENT"}, headers=_h(t))).json()["login"]
    async with sm() as s:
        gids = dict((await s.execute(text("SELECT name, id FROM account_groups"))).all())
    pricing = PricingTable(
        {gids["STANDARD-USD"]: {"EURUSD": SymbolPricing(1, "EURUSD", "EURUSD", 5, 10, 0, 3000)},
         gids["CENT-USC"]: {"EURUSD": SymbolPricing(1, "EURUSD", "EURUSD", 5, 4, 0, 3000)}},
        {"STANDARD-USD": gids["STANDARD-USD"], "CENT-USC": gids["CENT-USC"]})
    cache = QuoteCache()
    cache.connected = True
    cache.apply_tick(tick_msg("EURUSD", "1.08000", "1.08002"))
    hub = MarketDataHub(cache, lambda: pricing, flush_ms=10, authorizer=make_authorizer(sm, lambda: pricing))
    ws = FakeWS()
    task = asyncio.create_task(hub.serve(ws, gids["STANDARD-USD"], "STANDARD-USD"))
    ws.client({"op": "auth", "token": t["access_token"], "login": cent_login + 10_000_000})  # not theirs
    ws.client({"op": "auth", "token": t["access_token"], "login": cent_login})
    ws.client({"op": "subscribe", "symbols": ["EURUSD"]})
    async with asyncio.timeout(3):
        while not ws.quotes():
            await asyncio.sleep(0.02)
    assert ws.of_type("error")[0]["code"] == "ACCOUNT_NOT_FOUND"
    assert ws.of_type("authed")[0]["group"] == "CENT-USC"
    assert ws.quotes()[-1]["b"] == "1.07998"  # CENT markup (4 pts), not STANDARD (10)
    ws.inbox.put_nowait("__disconnect__")
    await task
