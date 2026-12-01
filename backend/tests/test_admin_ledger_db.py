"""The back office's per-currency ledger, on real PostgreSQL."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.models.enums import AccountType, UserRole
from app.services import ledger
from tests.test_deposits_db import _client, _staff, api  # noqa: F401  (fixture)
from tests.test_engine_db import env  # noqa: F401  (fixture)

DSN = os.environ.get("KT5_TEST_DATABASE_URL")
pytestmark = [pytest.mark.db, pytest.mark.skipif(not DSN, reason="KT5_TEST_DATABASE_URL not set")]
D = Decimal


async def test_cent_and_standard_money_never_mix(env, api):  # noqa: F811
    _, staff, _ = await _staff(env, UserRole.DEALER)  # read-only staff may look
    cent, user, client = await _client(env, AccountType.CENT)
    std, _, _ = await _client(env)
    for login, amount in ((cent, "10"), (cent, "5"), (std, "700")):
        await env.tx(ledger.deposit, login=login, amount_usd=amount, idempotency_key=uuid.uuid4().hex)
    await env.tx(ledger.credit_in, login=cent, amount="30", idempotency_key=uuid.uuid4().hex)
    assert (await api.get("/api/v1/admin/ledger?currency=USC", headers=client)).status_code == 403

    got = (await api.get(f"/api/v1/admin/ledger?currency=USC&q={cent}", headers=staff)).json()
    assert [(r["type"], r["amount"], r["ledger"]) for r in got["rows"]] == [
        ("CREDIT_IN", "30.00", "CREDIT"), ("DEPOSIT", "500.00", "BALANCE"), ("DEPOSIT", "1000.00", "BALANCE")]
    assert {(t["type"], t["ledger"], t["count"], t["amount"]) for t in got["totals"]} == {
        ("CREDIT_IN", "CREDIT", 1, "30.00"), ("DEPOSIT", "BALANCE", 2, "1500.00")}
    # the totals cover the whole filter, not only the page
    page = (await api.get(f"/api/v1/admin/ledger?currency=USC&q={cent}&limit=1&offset=1", headers=staff)).json()
    assert len(page["rows"]) == 1 and page["totals"] == got["totals"]

    standard = (await api.get("/api/v1/admin/ledger?currency=USD&limit=500", headers=staff)).json()
    assert all(r["login"] != cent for r in standard["rows"])
    assert any(r["login"] == std and r["amount"] == "700.00" for r in standard["rows"])

    only = (await api.get(f"/api/v1/admin/ledger?currency=USC&q={user.email}&entry_type=CREDIT_IN", headers=staff)).json()
    assert [r["type"] for r in only["rows"]] == ["CREDIT_IN"]
    today = datetime.now(UTC).date()
    for query, n in ((f"start={today}&end={today}", 3), (f"end={today - timedelta(days=1)}", 0)):
        r = (await api.get(f"/api/v1/admin/ledger?currency=USC&q={cent}&{query}", headers=staff)).json()
        assert len(r["rows"]) == n, query
    bad = await api.get(f"/api/v1/admin/ledger?currency=USC&start={today}&end={today - timedelta(days=1)}", headers=staff)
    assert bad.json()["error"] == "INVALID_PERIOD"
    assert (await api.get("/api/v1/admin/ledger?currency=EUR", headers=staff)).status_code == 422
