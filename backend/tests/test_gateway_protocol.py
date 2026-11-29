import asyncio
import struct
from decimal import Decimal

import pytest

from app.gateway.auth import generate_api_key, hash_api_key, ip_allowed, verify_api_key
from app.gateway.protocol import (
    Heartbeat,
    Hello,
    ProtocolError,
    Spec,
    Ticks,
    encode_frame,
    parse_message,
    read_frame,
)
from app.gateway.validator import SequenceGuard, TickReject, ValidationConfig, validate_tick
from app.market.quote import Quote
from tests.gateway_fakes import instrument

NOW = 1_764_300_000_000
EURUSD = instrument(1, "EURUSD", 5)
CFG = ValidationConfig(max_age_ms=5000, max_future_ms=1000)


def _reader(data: bytes) -> asyncio.StreamReader:
    r = asyncio.StreamReader()
    r.feed_data(data)
    r.feed_eof()
    return r


def _tick(bid="1.08123", ask="1.08125", ts=NOW, refresh=0, seq=1, sym="EURUSD"):
    return parse_message({"type": "ticks", "q": [[seq, sym, bid, ask, "1.083", "", ts, refresh]]}).q[0]


# ------------------------------------------------------------------ framing
async def test_frame_roundtrip():
    msg = {"type": "hb", "seq": 5, "t": NOW, "connected": True}
    assert await read_frame(_reader(encode_frame(msg)), 65536) == msg


def test_encoded_frame_is_compact_for_ea_substring_match():
    assert b'"type":"welcome"' in encode_frame({"type": "welcome", "v": 1})


@pytest.mark.parametrize("length", [0, 70000])
async def test_frame_size_rejected(length):
    with pytest.raises(ProtocolError) as e:
        await read_frame(_reader(struct.pack(">I", length) + b"{}"), 65536)
    assert e.value.code == "FRAME_SIZE"


async def test_bad_json_rejected():
    with pytest.raises(ProtocolError, match="BAD_MESSAGE"):
        await read_frame(_reader(struct.pack(">I", 3) + b"{x}"), 65536)


async def test_truncated_frame_is_eof():
    with pytest.raises(asyncio.IncompleteReadError):
        await read_frame(_reader(struct.pack(">I", 10) + b"{}"), 65536)


# ------------------------------------------------------------------ messages
def test_tick_array_parses_to_decimals():
    t = _tick()
    assert t.bid == Decimal("1.08123") and isinstance(t.bid, Decimal)
    assert t.high == Decimal("1.083") and t.low is None and t.refresh is False


def test_float_prices_rejected():
    with pytest.raises(ProtocolError, match="decimal string"):
        parse_message({"type": "ticks", "q": [[1, "EURUSD", 1.08123, "1.08125", "", "", NOW, 0]]})


@pytest.mark.parametrize("bad", ["-1.0", "1e-5", "abc", "1.0.0", " 1.0",
                                 "12345678901",  # 11 integer digits: overflows NUMERIC(18,8)
                                 "1.123456789"])  # 9 fractional digits
def test_malformed_price_strings_rejected(bad):
    with pytest.raises(ProtocolError):
        parse_message({"type": "ticks", "q": [[1, "EURUSD", bad, "1.08125", "", "", NOW, 0]]})


def test_largest_price_that_fits_the_column_accepted():
    t = parse_message({"type": "ticks", "q": [[1, "X", "9999999999.99999999", "9999999999.99999999",
                                               "", "", NOW, 0]]}).q[0]
    assert t.bid == Decimal("9999999999.99999999")


def test_wrong_tick_arity_rejected():
    with pytest.raises(ProtocolError):
        parse_message({"type": "ticks", "q": [[1, "EURUSD", "1.0", "1.0", NOW]]})


def test_unknown_type_rejected():
    with pytest.raises(ProtocolError, match="unknown message type"):
        parse_message({"type": "order", "symbol": "EURUSD"})


def test_message_types():
    assert isinstance(parse_message({"type": "hb", "seq": 1, "t": NOW}), Heartbeat)
    assert isinstance(parse_message({"type": "hello", "v": 1, "source": "s", "key": "k" * 20,
                                     "session": 1}), Hello)
    spec = parse_message({"type": "spec", "seq": 2, "spec": {
        "s": "EURUSD", "digits": 5, "point": "0.00001", "contract": "100000", "tick_size": "0.00001",
        "vmin": "0.01", "vmax": "100", "vstep": "0.01"}})
    assert isinstance(spec, Spec) and spec.spec.contract == Decimal("100000")
    assert isinstance(parse_message({"type": "ticks", "q": [[1, "X", "1", "1", "", "", NOW, 0]]}), Ticks)


def test_hello_key_not_in_repr():
    h = parse_message({"type": "hello", "v": 1, "source": "s", "key": "secret-key-123456789", "session": 1})
    assert "secret-key" not in repr(h)


# ------------------------------------------------------------------ validation
def test_valid_tick_passes():
    assert validate_tick(_tick(), EURUSD, NOW, CFG) is None


@pytest.mark.parametrize("kwargs,reason", [
    (dict(bid="0", ask="1.0"), TickReject.BAD_PRICE),
    (dict(bid="1.08130", ask="1.08120"), TickReject.CROSSED),
    (dict(bid="1.081234"), TickReject.PRECISION),
    (dict(ts=NOW - 5001), TickReject.TOO_OLD),
    (dict(ts=NOW + 1001), TickReject.FUTURE_TS),
])
def test_invalid_ticks(kwargs, reason):
    assert validate_tick(_tick(**kwargs), EURUSD, NOW, CFG) == reason


def test_trailing_zeros_are_not_extra_precision():
    assert validate_tick(_tick(bid="1.081200", ask="1.08125"), EURUSD, NOW, CFG) is None


def test_bid_equal_ask_allowed():
    assert validate_tick(_tick(bid="1.08125", ask="1.08125"), EURUSD, NOW, CFG) is None


def test_refresh_skips_age_but_not_future_or_price_checks():
    assert validate_tick(_tick(ts=NOW - 60_000, refresh=1), EURUSD, NOW, CFG) is None
    assert validate_tick(_tick(ts=NOW + 5000, refresh=1), EURUSD, NOW, CFG) == TickReject.FUTURE_TS
    assert validate_tick(_tick(bid="1.2", ask="1.1", refresh=1), EURUSD, NOW, CFG) == TickReject.CROSSED


def test_sequence_guard():
    g = SequenceGuard()
    assert g.observe(100).accepted
    assert g.observe(101).gap == 0
    assert not g.observe(101).accepted  # duplicate
    assert not g.observe(50).accepted  # regression
    r = g.observe(105)
    assert r.accepted and r.gap == 3


# ------------------------------------------------------------------ auth / quote
def test_api_key_hash_and_verify():
    key = generate_api_key()
    stored = hash_api_key(key)
    assert key not in stored and verify_api_key(key, stored)
    assert not verify_api_key(key + "x", stored)


def test_ip_allowed():
    assert ip_allowed("10.0.0.5", None)
    assert ip_allowed("10.0.0.5", "10.0.0.0/24")
    assert not ip_allowed("10.0.1.5", "10.0.0.0/24")
    assert not ip_allowed(None, "10.0.0.0/24")


def test_quote_redis_roundtrip_keeps_decimals():
    q = Quote(1, "EURUSD", Decimal("1.08123"), Decimal("1.08125"), None, Decimal("1.079"), NOW, NOW + 3, 42)
    back = Quote.from_redis_hash(1, "EURUSD", q.to_redis_hash())
    assert back == q
