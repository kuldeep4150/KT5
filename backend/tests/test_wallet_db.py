"""The main wallet: transfers to and from trading accounts, on real PostgreSQL."""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.models import Wallet
from app.models.enums import AccountType, JournalEntryType, OrderType, UserRole
from app.services import ledger
from app.services import wallet as wallets
from tests.test_deposits_db import DSN, _balance, _client, _staff, api  # noqa: F401  (fixtures)
from tests.test_engine_db import env  # noqa: F401  (fixture)
from tests.test_withdrawals_db import _holder

pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal


async def _move(api, auth, login, amount="100", direction="TO_ACCOUNT", rid=None):  # noqa: F811
    return await api.post("/api/v1/wallet/transfer", headers=auth, json={
        "direction": direction, "login": login, "amount": amount, "request_id": rid or uuid.uuid4().hex})


async def _books(env):  # noqa: F811
    async with env.sm() as s:
        drift = await s.scalar(text("SELECT count(*) FROM v_account_balance_drift"))
        unbalanced = await s.scalar(text(
            "SELECT count(*) FROM (SELECT jl.entry_id, la.currency FROM journal_lines jl "
            "JOIN ledger_accounts la ON la.id = jl.ledger_account_id GROUP BY 1, 2 "
            "HAVING sum(debit) <> sum(credit)) x"))
    assert (drift, unbalanced) == (0, 0)


async def test_every_user_has_one_wallet_with_its_own_number(env, api):  # noqa: F811
    _, _, one = await _client(env)
    _, user, two = await _client(env)
    a = (await api.get("/api/v1/wallet", headers=one)).json()
    first, again = await asyncio.gather(api.get("/api/v1/wallet", headers=two), api.get("/api/v1/wallet", headers=two))
    b = first.json()
    assert a["number"] >= 70000001 and a["number"] != b["number"] == again.json()["number"]
    assert (a["balance"], a["currency"], a["history"]) == ("0.00", "USD", [])
    async with env.sm() as s:
        assert len((await s.scalars(select(Wallet).where(Wallet.user_id == user.id))).all()) == 1


async def test_registering_creates_the_wallet(env, api):  # noqa: F811
    email = f"{uuid.uuid4().hex[:12]}@example.com"
    r = await api.post("/api/v1/auth/register", json={"email": email, "password": uuid.uuid4().hex,
                                                      "phone": "+919800000000", "full_name": "New Client"})
    assert r.status_code in (200, 201), r.text
    async with env.sm() as s:
        found = await s.scalar(text("SELECT count(*) FROM wallets w JOIN users u ON u.id = w.user_id "
                                    "WHERE u.email = :e").bindparams(e=email))
    assert found == 1


async def test_money_goes_to_an_account_and_back_exactly_once(env, api):  # noqa: F811
    login, _, auth = await _holder(env, "300")
    rid = uuid.uuid4().hex
    first, again = await asyncio.gather(_move(api, auth, login, rid=rid), _move(api, auth, login, rid=rid))
    assert first.status_code == again.status_code == 200
    assert sorted([first.json()["created"], again.json()["created"]]) == [False, True]
    assert await _balance(api, auth) == D("200.00") and await env.balance(login) == D("100.00")
    assert (await _move(api, auth, login, "101", rid=rid)).status_code == 409  # same id, other amount
    assert (await _move(api, auth, login, "200.01")).json()["error"] == "INSUFFICIENT_WALLET_FUNDS"
    assert (await _move(api, auth, login, "100.01", "TO_WALLET")).json()["error"] == "INSUFFICIENT_FUNDS"
    assert (await _move(api, auth, login, "0")).status_code in (409, 422)
    back = await _move(api, auth, login, "40", "TO_WALLET")
    assert (back.json()["wallet_balance"], back.json()["account_balance"]) == ("240.00", "60.00")
    history = (await api.get("/api/v1/wallet", headers=auth)).json()["history"]
    assert [(h["type"], h["amount"], h["balance_after"], h["login"]) for h in history] == [
        ("TRANSFER", "40.00", "240.00", login), ("TRANSFER", "-100.00", "200.00", login),
        ("DEPOSIT", "300.00", "300.00", None)]
    await _books(env)


async def test_a_cent_account_holds_100_usc_for_each_dollar(env, api):  # noqa: F811
    login, _, auth = await _holder(env, "50")
    user_id = None
    async with env.sm() as s:
        user_id = (await s.execute(text("SELECT user_id FROM trading_accounts WHERE login = :l")
                                   .bindparams(l=login))).scalar()
    cent = await env.account(AccountType.CENT, deposit="0")
    async with env.sm() as s, s.begin():
        await s.execute(text("UPDATE trading_accounts SET user_id = :u WHERE login = :l")
                        .bindparams(u=user_id, l=cent))
    assert (await _move(api, auth, cent, "12.34")).json()["account_balance"] == "1234.00"
    assert await _balance(api, auth) == D("37.66")
    assert (await _move(api, auth, cent, "12.35", "TO_WALLET")).json()["error"] == "INSUFFICIENT_FUNDS"
    assert (await _move(api, auth, cent, "12.34", "TO_WALLET")).json()["account_balance"] == "0.00"
    assert await _balance(api, auth) == D("50.00")
    await _books(env)


async def test_only_your_own_account_and_wallet(env, api):  # noqa: F811
    login, _, auth = await _holder(env)
    other_login, _, other = await _holder(env)
    assert (await _move(api, auth, other_login)).status_code == 404
    assert (await _move(api, other, login, direction="TO_WALLET")).status_code == 404
    assert (await _move(api, auth, 999999999)).status_code == 404
    assert (await api.get("/api/v1/admin/client-wallets", headers=auth)).status_code == 403
    assert await env.balance(login) == await env.balance(other_login) == D("0")


async def test_margin_in_use_stays_on_the_account(env, api):  # noqa: F811
    login, _, auth = await _holder(env, "2000")
    assert (await _move(api, auth, login, "2000")).status_code == 200
    await env.order(login, OrderType.BUY, "1")  # about 1080 margin
    assert (await _move(api, auth, login, "1500", "TO_WALLET")).status_code == 409
    assert (await _move(api, auth, login, "100", "TO_WALLET")).status_code == 200
    await _books(env)


async def test_two_transfers_cannot_spend_the_same_money(env, api):  # noqa: F811
    login, _, auth = await _holder(env, "150")
    both = await asyncio.gather(_move(api, auth, login), _move(api, auth, login))
    assert sorted(r.status_code for r in both) == [200, 409]
    assert await _balance(api, auth) == D("50.00") and await env.balance(login) == D("100.00")


async def test_the_database_itself_refuses_a_negative_wallet(env, api):  # noqa: F811
    _, user, auth = await _holder(env, "10")

    async def overdraw(s):
        w = await wallets.lock_wallet(s, user.id)
        mine = await wallets.wallet_ledger(s, w.number)
        cash = await ledger.house_ledger(s, mine.purpose.__class__.HOUSE_CASH, mine.currency)
        await ledger.post(s, entry_type=JournalEntryType.WITHDRAWAL, legs=ledger._move(mine, cash, D("10.01")),
                          login=None, idempotency_key=uuid.uuid4().hex)

    with pytest.raises(DBAPIError, match="wallet balance cannot be negative"):
        await env.tx(overdraw)
    assert await _balance(api, auth) == D("10.00")


async def test_a_transfer_is_not_reversed_by_hand_and_staff_see_the_wallets(env, api):  # noqa: F811
    _, staff, _ = await _staff(env, UserRole.SUPERADMIN)
    login, user, auth = await _holder(env, "80")
    entry = (await _move(api, auth, login, "30")).json()["entry_id"]
    r = await api.post(f"/api/v1/admin/accounts/{login}/ledger/{entry}/reverse", headers=staff,
                       json={"comment": "by hand"})
    assert r.json()["error"] == "NOT_REVERSIBLE"
    number = (await api.get("/api/v1/wallet", headers=auth)).json()["number"]
    listed = (await api.get(f"/api/v1/admin/client-wallets?q={number}", headers=staff)).json()
    assert listed["wallets"] == [{"number": number, "email": user.email, "name": user.full_name, "balance": "50.00"}]
    assert D(listed["total"]) >= D("50")
    assert (await api.get("/api/v1/admin/client-wallets?q=%25", headers=staff)).json()["wallets"] == []
    one = (await api.get(f"/api/v1/admin/client-wallets/{number}", headers=staff)).json()
    assert one["balance"] == "50.00" and len(one["history"]) == 2
    house = (await api.get("/api/v1/admin/overview", headers=staff)).json()["house"]
    assert len([h for h in house if h["purpose"] == "CLIENT_WALLET"]) == 1
