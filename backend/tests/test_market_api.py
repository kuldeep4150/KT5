from fastapi.testclient import TestClient

from app.api.market import MarketServices
from app.main import create_app
from app.market.cache import QuoteCache
from app.market.hub import MarketDataHub
from app.market.prices import PriceService
from tests.market_fakes import table, tick_msg


def _client(connected: bool = True) -> tuple[TestClient, QuoteCache]:
    cache = QuoteCache()
    cache.connected = connected
    cache.apply_tick(tick_msg(bid="1.08000", ask="1.08002"))
    svc = MarketServices(cache=cache, pricing=table, prices=PriceService(cache, table),
                         hub=MarketDataHub(cache, table, flush_ms=10), default_group="STANDARD-USD")
    return TestClient(create_app(svc)), cache


def test_health_reports_quote_feed():
    c, _ = _client()
    assert c.get("/health").json() == {"status": "ok", "quotes_live": True}
    c, _ = _client(connected=False)
    assert c.get("/health").json()["quotes_live"] is False


def test_symbols_for_display_group_in_order():
    c, _ = _client()
    assert [s["symbol"] for s in c.get("/api/v1/market/symbols").json()] == ["EURUSD", "GBPUSD", "USDJPY"]


def test_quotes_snapshot_is_group_priced():
    c, _ = _client()
    body = c.get("/api/v1/market/quotes?symbols=EURUSD,NOPE").json()
    assert body["group"] == "STANDARD-USD" and body["connected"] is True
    assert body["q"] == [{"s": "EURUSD", "b": "1.07995", "a": "1.08007", "h": None, "l": None, "sp": 12,
                          "t": 1_764_300_000_000, "st": "OK"}]


def test_too_many_symbols_rejected():
    c, _ = _client()
    assert c.get("/api/v1/market/quotes?symbols=" + ",".join(["X"] * 201)).status_code == 400


def test_websocket_end_to_end():
    c, cache = _client()
    with c.websocket_connect("/ws/quotes") as ws:
        assert ws.receive_json()["t"] == "welcome"
        ws.send_json({"op": "subscribe", "symbols": ["EURUSD"]})
        assert ws.receive_json() == {"t": "subscribed", "symbols": ["EURUSD"], "rejected": []}
        snap = ws.receive_json()
        assert snap["t"] == "q" and snap["q"][0]["b"] == "1.07995"
        ws.send_json({"op": "ping", "id": "abc"})
        assert ws.receive_json()["id"] == "abc"
