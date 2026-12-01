"""USDT withdrawals and the account's own commission, on real PostgreSQL."""

from __future__ import annotations

import asyncio
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete, select, update

from app.models import Instrument, SwapCharge, TradingAccount, WithdrawalRequest
from app.models.enums import OrderType, SwapMode, UserRole
from app.risk.policy import rollover_multiplier
from app.risk.service import RiskService
from tests.test_deposits_db import DSN, EVM, TRON, _balance, _client, _code, _staff, api  # noqa: F401  (fixtures)
from tests.test_engine_db import env  # noqa: F401  (fixture)

pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal
PASSWORD = "correct horse battery"


@pytest.fixture(autouse=True)
async def clean(env, monkeypatch):  # noqa: F811
    async def right(_hash, password):
        return password == PASSWORD

    monkeypatch.setattr("app.api.withdrawals.verify_password_async", right)
    async with env.sm() as s, s.begin():
        await s.execute(delete(WithdrawalRequest))


async def _funded(env, amount="1000"):  # noqa: F811
    login, user, auth = await _client(env)
    from app.services import ledger

    await env.tx(ledger.deposit, login=login, amount_usd=amount, idempotency_key=uuid.uuid4().hex)
    return login, user, auth


async def _in_wallet(env, user, amount="1000"):  # noqa: F811
    from app.services import wallet

    await env.tx(wallet.deposit, user_id=user.id, amount_usd=amount, idempotency_key=uuid.uuid4().hex)


async def _holder(env, amount="1000"):  # noqa: F811
    login, user, auth = await _client(env)
    await _in_wallet(env, user, amount)
    return login, user, auth


async def _ask(api, auth, amount="100", **extra):  # noqa: F811
    body = {"network": "TRC20", "address": TRON, "amount": amount, "request_id": uuid.uuid4().hex,
            "password": PASSWORD, **extra}
    return await api.post("/api/v1/withdrawals", headers=auth, json=body)


async def test_the_money_leaves_at_once_and_only_once(env, api):  # noqa: F811
    _, _, auth = await _holder(env)
    rid = uuid.uuid4().hex
    first, again = await asyncio.gather(_ask(api, auth, request_id=rid), _ask(api, auth, request_id=rid))
    assert first.status_code == again.status_code == 201 and first.json()["id"] == again.json()["id"]
    assert await _balance(api, auth) == D("900.00")
    assert (await _ask(api, auth, "200", request_id=rid)).json()["error"] == "REQUEST_ID_REUSED"
    assert (await _ask(api, auth, "900.01")).json()["error"] == "INSUFFICIENT_WALLET_FUNDS"
    assert (await _ask(api, auth, "9")).json()["error"] == "BELOW_MINIMUM"
    assert (await _ask(api, auth, password="wrong")).json()["error"] == "INVALID_PASSWORD"
    assert (await _ask(api, auth, address=EVM)).json()["error"] == "INVALID_ADDRESS"
    assert await _balance(api, auth) == D("900.00")


async def test_two_requests_cannot_spend_the_same_money(env, api):  # noqa: F811
    _, _, auth = await _holder(env, "150")
    both = await asyncio.gather(_ask(api, auth), _ask(api, auth))
    assert sorted(r.status_code for r in both) == [201, 409]
    assert await _balance(api, auth) == D("50.00")


async def test_money_on_a_trading_account_cannot_be_withdrawn_directly(env, api):  # noqa: F811
    login, _, auth = await _funded(env, "5000")
    assert (await _ask(api, auth)).json()["error"] == "INSUFFICIENT_WALLET_FUNDS"
    old = await api.post(f"/api/v1/accounts/{login}/withdrawals", headers=auth, json={})
    assert old.status_code in (404, 405)  # the old way is gone
    assert await env.balance(login) == D("5000.00")


async def test_two_step_users_must_give_a_code(env, api):  # noqa: F811
    user, auth, secret = await _staff(env, UserRole.CLIENT)
    await _in_wallet(env, user, "500")
    assert (await _ask(api, auth)).json()["error"] == "MFA_REQUIRED"
    assert (await _ask(api, auth, code="000000x")).json()["error"] == "MFA_INVALID"
    assert (await _ask(api, auth, code=_code(secret))).status_code == 201


async def test_paid_keeps_the_money_out_and_rejected_gives_it_back_once(env, api):  # noqa: F811
    _, staff, _ = await _staff(env)
    login, _, auth = await _holder(env)
    one, two = (await _ask(api, auth)).json()["id"], (await _ask(api, auth)).json()["id"]
    tx = secrets.token_hex(32)
    base = "/api/v1/admin/withdrawals"
    body = {"tx_hash": tx, "comment": "sent from the company wallet"}
    assert (await api.post(f"{base}/{one}/paid", headers=auth, json=body)).status_code == 403
    assert (await api.post(f"{base}/{one}/paid", headers=staff, json=body)).status_code == 200
    assert (await api.post(f"{base}/{one}/reject", headers=staff, json={"comment": "late"})
            ).json()["error"] == "ALREADY_DECIDED"
    assert (await api.post(f"{base}/{two}/paid", headers=staff, json=body)).json()["error"] == "TRANSACTION_ALREADY_USED"
    async with env.sm() as s:
        entry = (await s.get(WithdrawalRequest, two)).entry_id
    manual = await api.post(f"/api/v1/admin/accounts/{login}/ledger/{entry}/reverse", headers=staff,
                            json={"comment": "by hand"})
    assert manual.status_code in (404, 409)  # a wallet entry belongs to no trading account
    first, second = await asyncio.gather(
        api.post(f"{base}/{two}/reject", headers=staff, json={"comment": "wrong address"}),
        api.post(f"{base}/{two}/reject", headers=staff, json={"comment": "wrong address"}))
    assert sorted([first.status_code, second.status_code]) == [200, 409]
    assert await _balance(api, auth) == D("900.00")
    notes = (await api.get("/api/v1/notifications", headers=auth)).json()
    assert sorted(n["title"] for n in notes) == ["Withdrawal of 100.00 USDT paid",
                                                "Withdrawal of 100.00 USDT rejected"]


async def test_staff_cannot_pay_their_own(env, api):  # noqa: F811
    user, auth, secret = await _staff(env)
    await _in_wallet(env, user, "500")
    mine = (await _ask(api, auth, code=_code(secret))).json()["id"]
    r = await api.post(f"/api/v1/admin/withdrawals/{mine}/reject", headers=auth, json={"comment": "mine"})
    assert r.json()["error"] == "SELF_DEALING"


async def test_an_old_request_taken_from_an_account_is_refunded_to_that_account(env, api):  # noqa: F811
    from app.models.enums import CryptoNetwork, WithdrawalStatus
    from app.services import ledger

    _, staff, _ = await _staff(env)
    login, user, auth = await _funded(env)
    async with env.sm() as s, s.begin():
        old = WithdrawalRequest(user_id=user.id, account_login=login, request_id=uuid.uuid4().hex,
                                network=CryptoNetwork.TRC20, address=TRON, amount=D("100"),
                                status=WithdrawalStatus.PENDING)
        s.add(old)
        await s.flush()

        async def state(_acct):
            raise AssertionError("no open positions")

        booked = await ledger.withdraw(s, login=login, amount_usd="100", idempotency_key=f"usdtw:{old.id}",
                                       state=state, reference=("USDT_WITHDRAWAL", str(old.id)))
        old.entry_id = booked.entry_id
    manual = await api.post(f"/api/v1/admin/accounts/{login}/ledger/{booked.entry_id}/reverse", headers=staff,
                            json={"comment": "by hand"})
    assert manual.json()["error"] == "NOT_REVERSIBLE"
    r = await api.post(f"/api/v1/admin/withdrawals/{old.id}/reject", headers=staff, json={"comment": "refused"})
    assert r.status_code == 200
    assert await env.balance(login) == D("1000.00") and await _balance(api, auth) == D("0")


async def test_an_accounts_own_commission_is_charged_on_opening_only(env, api):  # noqa: F811
    _, staff, _ = await _staff(env)
    login, _, auth = await _funded(env, "10000")
    url = f"/api/v1/admin/accounts/{login}"
    assert (await api.patch(url, headers=auth, json={"commission_per_lot": "0"})).status_code == 403
    assert (await api.patch(url, headers=staff, json={"commission_per_lot": "-1"})).status_code == 422
    assert (await api.patch(url, headers=staff, json={"leverage": None})).status_code == 422
    # the fixture gives EURUSD its own 3.50, which wins; USDJPY has none, so the account's applies
    assert (await api.patch(url, headers=staff, json={"commission_per_lot": "7"})).status_code == 200
    r = await env.order(login, OrderType.BUY, "2", symbol="USDJPY")
    assert await env.balance(login) == D("9986.00")
    closed = await env.tx(env.engine.close, login=login, ticket=r.position_ticket)
    async with env.sm() as s:
        from app.models import Deal

        assert (await s.get(Deal, closed.deal_ticket)).commission == D("0")
    assert (await api.patch(url, headers=staff, json={"commission_per_lot": None})).status_code == 200
    async with env.sm() as s:
        assert (await s.get(TradingAccount, login)).commission_per_lot is None


async def test_swap_with_no_triple_day_charges_every_night_once(env, api):  # noqa: F811
    assert [rollover_multiplier(datetime(2026, 11, d).date(), 0) for d in range(23, 30)] == [1] * 7
    login, _, _ = await _funded(env, "10000")
    async with env.sm() as s:
        before = (await s.execute(select(Instrument.swap_mode, Instrument.swap_long, Instrument.swap_short,
                                         Instrument.triple_swap_day).where(Instrument.symbol == "USDJPY"))).one()

    async def setting(mode, long_, short, triple):
        async with env.sm() as s, s.begin():
            await s.execute(update(Instrument).where(Instrument.symbol == "USDJPY").values(
                swap_mode=mode, swap_long=long_, swap_short=short, triple_swap_day=triple))

    await setting(SwapMode.MONEY_PER_LOT, D("-15"), D("-15"), 0)
    try:
        r = await env.order(login, OrderType.SELL, "2", symbol="USDJPY")
        risk = RiskService(env.sm, env.engine, swap_rollover_hour_utc=22)
        saturday = datetime.now(UTC).date()
        saturday += timedelta(days=(5 - saturday.weekday()) % 7 + 7)
        risk.clock = lambda: datetime.combine(saturday, datetime.min.time(), tzinfo=UTC)
        await risk.rollover(saturday)
        await risk.rollover(saturday)
        async with env.sm() as s:
            charge = await s.get(SwapCharge, (r.position_ticket, saturday))
        assert (charge.amount, charge.days) == (D("-30.00"), 1)
    finally:
        await setting(*before)
