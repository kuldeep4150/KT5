import asyncio

import pytest

from app.market.cache import QuoteCache
from app.market.hub import MarketDataHub
from app.market.quote import QuoteStatus
from tests.market_fakes import NOW, STD, VIP, FakeWS, table, tick_msg


@pytest.fixture
def hub():
    cache = QuoteCache()
    cache.connected = True
    return cache, MarketDataHub(cache, table, flush_ms=20, max_symbols=2, send_timeout_s=0.2)


async def _run(hub_, ws, group=STD, name="STANDARD-USD"):
    return asyncio.create_task(hub_.serve(ws, group, name))


async def _until(pred, timeout=2.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


async def test_welcome_lists_group_symbols(hub):
    cache, h = hub
    ws = FakeWS()
    t = await _run(h, ws)
    await _until(lambda: ws.of_type("welcome"))
    assert ws.of_type("welcome")[0] == {"t": "welcome", "group": "STANDARD-USD",
                                        "symbols": ["EURUSD", "GBPUSD", "USDJPY"]}
    ws.client({"op": "x"})
    ws.inbox.put_nowait("__disconnect__")
    await t


async def test_subscribe_sends_snapshot_then_live_group_priced_updates(hub):
    cache, h = hub
    cache.apply_tick(tick_msg(bid="1.08000", ask="1.08002"))
    ws = FakeWS()
    t = await _run(h, ws)
    ws.client({"op": "subscribe", "symbols": ["EURUSD"]})
    await _until(lambda: ws.quotes())
    assert ws.of_type("subscribed")[0] == {"t": "subscribed", "symbols": ["EURUSD"], "rejected": []}
    assert ws.quotes()[0]["b"] == "1.07995"  # snapshot, STANDARD markup applied
    cache.apply_tick(tick_msg(bid="1.08100", ask="1.08102", r=NOW + 1))
    await _until(lambda: len(ws.quotes()) == 2)
    assert ws.quotes()[1]["b"] == "1.08095"
    ws.inbox.put_nowait("__disconnect__")
    await t


async def test_two_groups_get_their_own_prices_from_one_tick(hub):
    cache, h = hub
    std, vip = FakeWS(), FakeWS()
    ts = [await _run(h, std), await _run(h, vip, VIP, "VIP")]
    for ws in (std, vip):
        ws.client({"op": "subscribe", "symbols": ["EURUSD"]})
    await _until(lambda: std.of_type("subscribed") and vip.of_type("subscribed"))
    cache.apply_tick(tick_msg(bid="1.08000", ask="1.08002"))
    await _until(lambda: std.quotes() and vip.quotes())
    assert (std.quotes()[0]["b"], std.quotes()[0]["sp"]) == ("1.07995", 12)
    assert (vip.quotes()[0]["b"], vip.quotes()[0]["sp"]) == ("1.08000", 2)
    for ws in (std, vip):
        ws.inbox.put_nowait("__disconnect__")
    await asyncio.gather(*ts)


async def test_updates_are_conflated_to_latest_per_symbol(hub):
    cache, h = hub
    ws = FakeWS()
    t = await _run(h, ws)
    ws.client({"op": "subscribe", "symbols": ["EURUSD", "GBPUSD"]})
    await _until(lambda: ws.of_type("subscribed"))
    for i in range(50):  # a burst inside one 20 ms flush window
        cache.apply_tick(tick_msg(bid=f"1.08{i:03d}", ask=f"1.08{i + 2:03d}", r=NOW + i))
    cache.apply_tick(tick_msg("GBPUSD", "1.26000", "1.26002"))
    await _until(lambda: {e["s"] for e in ws.quotes()} == {"EURUSD", "GBPUSD"})
    await asyncio.sleep(0.05)
    eur = [e for e in ws.quotes() if e["s"] == "EURUSD"]
    assert len(eur) < 50 and eur[-1]["b"] == "1.08044"  # last tick 1.08049 - 5 pts markup
    ws.inbox.put_nowait("__disconnect__")
    await t


async def test_status_change_is_pushed_without_a_tick(hub):
    cache, h = hub
    cache.apply_tick(tick_msg())
    ws = FakeWS()
    t = await _run(h, ws)
    ws.client({"op": "subscribe", "symbols": ["EURUSD"]})
    await _until(lambda: ws.quotes())
    cache.apply_status("EURUSD", QuoteStatus.SUSPECT)
    await _until(lambda: ws.quotes()[-1]["st"] == "SUSPECT")
    ws.inbox.put_nowait("__disconnect__")
    await t


async def test_unknown_disabled_and_over_limit_symbols_rejected(hub):
    cache, h = hub
    vip = FakeWS()
    t = await _run(h, vip, VIP, "VIP")
    vip.client({"op": "subscribe", "symbols": ["EURUSD", "GBPUSD", "BTCUSD"]})
    await _until(lambda: vip.of_type("subscribed"))
    assert vip.of_type("subscribed")[0]["rejected"] == ["GBPUSD", "BTCUSD"]  # disabled for VIP, unknown
    vip.inbox.put_nowait("__disconnect__")
    await t

    std = FakeWS()
    t = await _run(h, std)
    std.client({"op": "subscribe", "symbols": ["EURUSD", "GBPUSD", "USDJPY"]})  # max_symbols=2
    await _until(lambda: std.of_type("subscribed"))
    assert std.of_type("subscribed")[0] == {"t": "subscribed", "symbols": ["EURUSD", "GBPUSD"],
                                            "rejected": ["USDJPY"]}
    std.inbox.put_nowait("__disconnect__")
    await t


async def test_unsubscribe_stops_updates_and_cleans_index(hub):
    cache, h = hub
    ws = FakeWS()
    t = await _run(h, ws)
    ws.client({"op": "subscribe", "symbols": ["EURUSD"]})
    await _until(lambda: ws.of_type("subscribed"))
    ws.client({"op": "unsubscribe", "symbols": ["EURUSD"]})
    await _until(lambda: ws.of_type("unsubscribed"))
    cache.apply_tick(tick_msg())
    await asyncio.sleep(0.05)
    assert ws.quotes() == [] and h._by_symbol == {} and h.connections == 1
    ws.inbox.put_nowait("__disconnect__")
    await t


async def test_bad_requests_get_errors_not_disconnects(hub):
    cache, h = hub
    ws = FakeWS()
    t = await _run(h, ws)
    ws.inbox.put_nowait("not json")
    ws.client({"op": "subscribe", "symbols": "EURUSD"})
    ws.client({"op": "ping", "id": 7})
    await _until(lambda: ws.of_type("pong"))
    assert [e["code"] for e in ws.of_type("error")] == ["BAD_REQUEST", "BAD_REQUEST"]
    assert ws.of_type("pong")[0]["id"] == 7 and not ws.closed
    ws.inbox.put_nowait("__disconnect__")
    await t


async def test_disconnect_removes_session(hub):
    cache, h = hub
    ws = FakeWS()
    t = await _run(h, ws)
    ws.client({"op": "subscribe", "symbols": ["EURUSD"]})
    await _until(lambda: ws.of_type("subscribed"))
    assert h.connections == 1
    ws.inbox.put_nowait("__disconnect__")
    await t
    assert h.connections == 0 and ws.closed


async def test_slow_client_is_disconnected_and_cannot_block_others(hub):
    cache, h = hub
    slow, fast = FakeWS(slow=True), FakeWS()
    ts = await _run(h, slow)
    tf = await _run(h, fast)
    slow.client({"op": "subscribe", "symbols": ["EURUSD"]})  # its 'subscribed' reply stalls
    fast.client({"op": "subscribe", "symbols": ["EURUSD"]})
    await _until(lambda: fast.of_type("subscribed"))
    cache.apply_tick(tick_msg())
    await _until(lambda: fast.quotes())
    await asyncio.wait_for(ts, 2)  # send_timeout 0.2 s -> session ended
    assert slow.closed and h.connections == 1
    fast.inbox.put_nowait("__disconnect__")
    await tf


async def test_connection_cap_refuses_extra_clients():
    cache = QuoteCache()
    h = MarketDataHub(cache, table, flush_ms=20, max_connections=1)
    first, second = FakeWS(), FakeWS()
    t = await _run(h, first)
    await _until(lambda: first.of_type("welcome"))
    await asyncio.wait_for(h.serve(second, STD, "STANDARD-USD"), 1)
    assert second.of_type("error")[0]["code"] == "BUSY" and second.closed
    assert h.connections == 1
    first.inbox.put_nowait("__disconnect__")
    await t
    assert h.connections == 0
