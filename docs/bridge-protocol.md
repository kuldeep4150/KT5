# KT5 Bridge Protocol v1

The protocol between `KT5_PRICE_BRIDGE.mq5` (running in an MT5 terminal) and the KT5 Market Gateway.
**The bridge is a read-only price feed.** Nothing in this protocol can place, modify or read orders. The
gateway never sends trading instructions, and the EA contains no trade functions.

## Transport

* TCP. The EA supports TLS via `SocketTlsHandshake`. The gateway loads a certificate when one is configured, or TLS is
  terminated at an nginx `stream` proxy in front of it.
* **TLS is mandatory outside dev.** The `hello` carries the API key, and anyone holding it can inject prices into the
  B-book. The gateway refuses to start with `KT5_ENV≠dev` and no certificate, unless `KT5_GATEWAY_ALLOW_PLAINTEXT=true`
  (only for a TLS proxy in front). It binds to `127.0.0.1` by default.
* At most 2 unauthenticated connections per source address (16 in total), so one host can't lock the bridge out.
* Every message is a frame: a **4-byte unsigned big-endian length `N`** (1 ≤ N ≤ 65,536) followed by `N` bytes
  of UTF-8 JSON (one object with a `"type"` field).
* Messages are compact JSON with no extra whitespace. The EA parses the gateway's replies by substring match, so the
  gateway must keep that exact format (orjson default).

## Numbers

* **Prices and volumes are JSON strings** (`"1.08123"`, at most 10 integer and 8 fractional digits, matching `NUMERIC(18,8)`), produced in MQL5 by `DoubleToString(x, digits)`. The gateway
  rejects a price sent as a JSON number, so no binary floating point ever reaches the server.
* Timestamps are integer **UTC milliseconds**. MT5 tick times are in the broker's *trade-server* time zone. The EA
  converts them using `offset = round(TimeTradeServer() − TimeGMT(), 15 min)`, so the VM clock must be NTP-synced.

## Sequence numbers

Each frame after `hello` carries a `seq` (a tick item carries its own). `seq` is strictly increasing for the lifetime of the
EA, and starts at `session_ms × 1,000,000` for each connection. It therefore also increases across reconnects
and EA restarts, as long as the VM clock moves forward.

| Gateway sees | Action |
|---|---|
| `seq ≤ last seen in this connection` | item dropped (duplicate/replay) |
| `seq > last + 1` | accepted, `SEQUENCE_GAP` bridge event recorded |

## Bridge → Gateway

### `hello`: first frame, must arrive within 5 s of connecting
```json
{"type":"hello","v":1,"source":"mt5-feed-1","key":"kt5b_…","session":1764300000000,
 "tz_offset_s":7200,"terminal":{"company":"…","server":"…","build":4620,"connected":true},
 "symbols":["EURUSD","GBPUSD"]}
```

### `spec`: one per symbol, sent after `welcome`
```json
{"type":"spec","seq":1764300000000000001,"spec":{"s":"EURUSD","digits":5,"point":"0.00001",
 "contract":"100000","tick_size":"0.00001","vmin":"0.01","vmax":"100","vstep":"0.01",
 "base":"EUR","profit":"USD","margin":"EUR"}}
```
The gateway takes **one** value from this: `contract`, the size of one lot. It updates `instruments.contract_size`
(audited as `instrument.contract_size_from_feed`), and a group's lot multiplier applies on top, so a cent lot stays
0.01 of it. The size **never changes while the symbol has an open position or pending order**: the change waits, is
retried every few seconds, and is logged. A waiting change is forgotten if the gateway restarts until the bridge
reconnects and reports it again. Sizes that are zero, negative or above 10,000,000 are ignored. With more than one
bridge source, the latest report wins.

Every other difference between the spec and the `instruments` row is only recorded as a `SYMBOL_SPEC` bridge event;
those values change only through the admin.

### `ticks`: batch of up to 200 items
```json
{"type":"ticks","q":[[1764300000000000002,"EURUSD","1.08123","1.08125","1.08300","1.07900",1764300000123,0]]}
```
Item = `[seq, source_symbol, bid, ask, day_high, day_low, ts_utc_ms, refresh]`. `day_high`/`day_low` may be `""`.

`refresh = 1` re-sends an **unchanged** current quote for a symbol that has not ticked for 1 s. The EA sends a refresh only
when all three hold:
1. The terminal is connected to its trade server.
2. The symbol's quote session is open now.
3. The symbol's last real tick is < 30 s old.

Refresh items skip the gateway's tick-age check, because their timestamp is the original tick's. They keep quiet-but-live
symbols from going STALE while still letting a dead feed, a closed market or a frozen symbol go STALE.

How the gateway handles a refresh:

| Refresh price vs. last published | Treated as | Redis | `kt5:ticks` / tick storage |
|---|---|---|---|
| unchanged | **keepalive** | only `rts` + `status` updated | not published, not stored |
| different (e.g. the snapshot after a reconnect) | a real tick | full update | published and stored |

Without this, every quiet symbol would emit a duplicate "tick" each second, which would inflate bar tick volume and
repaint charts.

### `hb`: heartbeat every 1 s
```json
{"type":"hb","seq":1764300000000000150,"t":1764300001000,"connected":true,"tz":7200}
```

## Gateway → Bridge

| Frame | Meaning |
|---|---|
| `{"type":"welcome","v":1,"server_time":…,"hb_ms":1000,"timeout_ms":5000}` | Authenticated. Start streaming |
| `{"type":"error","code":"AUTH_FAILED","msg":"…"}` | Followed by close. Codes: `AUTH_FAILED`, `AUTH_TIMEOUT`, `UNSUPPORTED_VERSION`, `BAD_MESSAGE`, `FRAME_SIZE`, `REPLACED` |

## Liveness

* No frame for `timeout_ms` (5 s): the gateway closes the connection (`HEARTBEAT_TIMEOUT`) and marks all symbols STALE.
* A new authenticated connection for the same source replaces the old one (the old one receives `REPLACED`).
* The EA reconnects with exponential backoff: 1 s, 2 s, 4 s … up to 30 s, plus jitter.

## Tick validation (gateway)

A tick that fails any check is dropped, and an `INVALID_TICK` event is recorded at most once per symbol and reason per minute.

| Check | Reject code |
|---|---|
| symbol maps to an active instrument via `instruments.source_symbol` | `UNKNOWN_SYMBOL` |
| `bid > 0` and `ask > 0` | `BAD_PRICE` |
| `ask ≥ bid` | `CROSSED` |
| price has no more decimals than `instrument.digits` | `PRECISION` |
| `now − ts ≤ 5,000 ms` (skipped for refresh) | `TOO_OLD` |
| `ts − now ≤ 1,000 ms` | `FUTURE_TS` |

## Spike filter (gateway)

A tick that passes the checks above can still be wrong, for example a broker glitch printing EURUSD at 0.1081. In a
B-book, one such tick would trigger SL/TP and stop-outs. The filter runs after validation, per instrument
(code: `app/gateway/spike.py`):

* **jump** = the larger of the **bid** move and the **ask** move vs the reference (the last accepted bid/ask), in %.
  Each side is checked on its own. A spread blow-out (bid −50 %, ask +50 %) leaves the mid unchanged, but would
  still fire every BUY stop-loss (evaluated on bid) and every SELL stop-loss (on ask).
* `jump ≤ instruments.max_tick_jump_pct` (default **1 %**, **2 %** for XAUUSD): accepted.
* Larger jumps are **held**: not published, not stored. The symbol becomes **`SUSPECT`** at once, so execution must not
  trade it at the old price either. Then:
  * `instruments.spike_confirm_ticks` (default **3**) consecutive real ticks near the new level → **confirmed**. The
    latest tick is published and becomes the new reference (`SPIKE_CONFIRMED`).
  * A tick back near the reference → the held level was a glitch (`SPIKE_REJECTED`). That tick is published.
  * A tick at yet another level restarts the hold at that level.
  * A hold expires after `KT5_SPIKE_HOLD_MAX_MS` (5 s) **with no consistent real tick**, measured from the last
    one rather than from the hold's start. A genuine move on sparse ticks (weekend open, quiet gold) therefore still
    confirms, and confirmations restart after an expiry. Held ticks don't count as live, so a long hold turns the
    symbol STALE after 3 s.
* **Refresh items never count as confirmations and never keep a hold alive.** The EA re-sending a stuck glitch price
  every second can't confirm it.
* The reference survives reconnects, so a weekend gap must be confirmed like any other jump. On gateway start it is
  **seeded from the last quote in Redis**. Only an instrument with no stored quote accepts its first tick unchecked.
* Not covered: a feed that walks away in many steps, each below the threshold. That's a data-integrity problem for
  monitoring, not something a per-tick filter can catch.
* `spike_confirm_ticks = 1` effectively disables holding for an instrument.

Each hold records `SPIKE_HELD` in `bridge_events`, with the reference, jump %, prices and sequence number.

## Gateway outputs (Redis)

| Key / channel | Content |
|---|---|
| `kt5:quote:{SYMBOL}` (hash) | `bid ask high low ts rts seq status`. Prices are strings, `ts` = source UTC ms, `rts` = gateway receive ms, `status` = `OK` / `SUSPECT` / `STALE` |
| `kt5:ticks` (pub/sub) | one JSON message per accepted price change (never keepalives): `{"s","b","a","h","l","t","r","q"}` |
| `kt5:quote-keepalive` (pub/sub) | `{"s":[symbols],"r":received_ms}` for unchanged quotes: liveness only, no price |
| `kt5:quote-status` (pub/sub) | `{"s":"EURUSD","status":"STALE","at":…}` on every transition |

Quotes here are **raw** (before markup). Spread markup per group is applied downstream (Phase C/E). Consumers that
execute trades must use a quote **only when `status = OK`** and must also check `rts` age themselves.
