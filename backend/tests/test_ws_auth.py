import asyncio

import pytest

from app.market.cache import QuoteCache
from app.market.hub import AuthRejected, MarketDataHub
from tests.market_fakes import STD, VIP, FakeWS, table, tick_msg

TOKEN = "good-token"


async def authorizer(token: str, login: int) -> tuple[int, str]:
    if token != TOKEN:
        raise AuthRejected("INVALID_TOKEN", "bad token")
    if login == 2002:
        return VIP, "VIP"
    if login == 1001:
        return STD, "STANDARD-USD"
    raise AuthRejected("ACCOUNT_NOT_FOUND", "no such account")


async def _until(pred, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


@pytest.fixture
def hub():
    cache = QuoteCache()
    cache.connected = True
    cache.apply_tick(tick_msg("EURUSD", "1.08000", "1.08002"))
    cache.apply_tick(tick_msg("GBPUSD", "1.26000", "1.26002"))
    return cache, MarketDataHub(cache, table, flush_ms=10, authorizer=authorizer)


async def test_auth_switches_pricing_to_the_accounts_group(hub):
    cache, h = hub
    ws = FakeWS()
    t = asyncio.create_task(h.serve(ws, STD, "STANDARD-USD"))
    ws.client({"op": "subscribe", "symbols": ["EURUSD", "GBPUSD"]})
    await _until(lambda: len(ws.quotes()) >= 2)
    assert {e["s"]: e["b"] for e in ws.quotes()}["EURUSD"] == "1.07995"  # STANDARD markup

    ws.client({"op": "auth", "token": TOKEN, "login": 2002})
    await _until(lambda: ws.of_type("authed"))
    authed = ws.of_type("authed")[0]
    assert authed == {"t": "authed", "login": 2002, "group": "VIP", "symbols": ["EURUSD"], "dropped": ["GBPUSD"]}
    await _until(lambda: ws.quotes()[-1]["b"] == "1.08000")  # re-priced immediately, VIP = raw

    cache.apply_tick(tick_msg("GBPUSD", "1.26100", "1.26102", r=2))  # dropped symbol: no longer sent
    await asyncio.sleep(0.05)
    assert all(e["s"] != "GBPUSD" or e["b"] != "1.26100" for e in ws.quotes())
    ws.inbox.put_nowait("__disconnect__")
    await t


async def test_auth_failures_reported_then_connection_closed(hub):
    _, h = hub
    ws = FakeWS()
    t = asyncio.create_task(h.serve(ws, STD, "STANDARD-USD"))
    ws.client({"op": "auth", "token": TOKEN, "login": 9999})
    ws.client({"op": "auth", "token": "x", "login": 1001})
    ws.client({"op": "auth", "token": TOKEN, "login": "1001"})  # wrong type: BAD_REQUEST, not a failure
    await _until(lambda: len(ws.of_type("error")) == 3)
    assert [e["code"] for e in ws.of_type("error")] == ["ACCOUNT_NOT_FOUND", "INVALID_TOKEN", "BAD_REQUEST"]
    for _ in range(3):
        ws.client({"op": "auth", "token": "x", "login": 1001})
    await asyncio.wait_for(t, 2)  # 5th failure closes the connection
    assert ws.closed and h.connections == 0


async def test_auth_unavailable_without_authorizer():
    cache = QuoteCache()
    h = MarketDataHub(cache, table, flush_ms=10)
    ws = FakeWS()
    t = asyncio.create_task(h.serve(ws, STD, "STANDARD-USD"))
    ws.client({"op": "auth", "token": TOKEN, "login": 1001})
    await _until(lambda: ws.of_type("error"))
    assert ws.of_type("error")[0]["code"] == "AUTH_UNAVAILABLE"
    ws.inbox.put_nowait("__disconnect__")
    await t
