# KT5 Market Data API (Phase C)

How prices get from Redis to the web terminal and to the trading engine.
Code: `backend/app/market/` (cache, pricing, prices, hub) and `backend/app/api/market.py`.
Run: `uvicorn app.main:app`.

```
gateway ──► Redis ──► QuoteCache (per API process, pub/sub + hash bootstrap)
                         ├──► MarketDataHub ──► WebSocket clients   (group-priced, conflated)
                         ├──► REST /api/v1/market/*
                         └──► PriceService.executable()  ◄── trading engine (Phase F/G)
```

## Group pricing

The same function, `apply_markup`, prices both what a client **sees** and what the engine **fills**, so they can't differ.

* Markup comes from `group_symbols.spread_markup_points`, falling back to `instruments.spread_markup_points`. It's applied in
  whole points: `bid −= ⌊m/2⌋`, `ask += ⌈m/2⌉` (an odd markup puts the extra point on the ask).
* If the result is narrower than `instruments.min_spread_points`, it's widened around the mid the same way.
* Day high/low are bid prices and get the bid-side shift.
* `group_symbols.enabled = false` hides a symbol from that group: it can't be subscribed, quoted or traded.
* Prices stay `Decimal` on the instrument's grid end to end, and travel as **strings** on the wire.

Until Phase D, every client is priced with the display group `KT5_WS_DEFAULT_GROUP` (default `STANDARD-USD`).
Phase D will resolve the group from the account in the client's token.

## Execution contract: `PriceService.executable(group_id, symbol)`

The trading engine must take prices **only** from here. It returns the group-priced quote, or a rejection:

| Rejection | When |
|---|---|
| `UNKNOWN_SYMBOL` | not configured for the group |
| `SYMBOL_DISABLED` | `group_symbols.enabled = false` |
| `NO_PRICE` | no quote received yet |
| `PRICE_STALE` | status STALE, **or** the cache lost Redis, **or** the quote's age > `stale_after_ms` (catches a silently frozen cache) |
| `PRICE_SUSPECT` | the spike filter is holding a jump |
| `PRICING_ERROR` | the quote can't be priced with the current config (e.g. instrument digits changed while quotes were cached) |

`executable()` never raises for a bad price or configuration: the engine always gets a quote or a rejection.

**Quote age is measured on the API process's own monotonic clock**, from the moment the last tick or keepalive *arrived*,
never from the gateway's timestamps. If the gateway host's clock ran 5 s ahead, a frozen quote would otherwise look
fresh for 5 s extra; a wall-clock step can't affect it either. Only the one-off bootstrap from Redis estimates an age
from the gateway's stamp.

Fill rule for Phase F: Buy at `ask`, Sell at `bid`, close Buy at `bid`, close Sell at `ask`, using this result.

## Quote cache behavior

* On start it subscribes to `kt5:ticks`, `kt5:quote-keepalive` and `kt5:quote-status` **first**, then reads every
  `kt5:quote:*` hash, then applies the buffered messages. Nothing published in between is lost.
* Messages are applied **in arrival order**; Redis preserves publish order. There is deliberately no timestamp-based
  "ignore older" filter: after a gateway clock step-back it would discard every new tick and freeze the old price.
* If the Redis subscription fails or ends, **every quote is marked STALE** and the cache reconnects with backoff
  (0.5 s up to 10 s).
* A keepalive refreshes a quote's receive time without notifying clients, unless it changes the status
  (e.g. STALE → OK).
* **Local expiry** (every 250 ms): a quote silent for longer than its `stale_after_ms` is marked STALE in the cache, and
  that status is pushed to clients. What clients *see* therefore matches what the engine may *use*, even if the gateway's
  status messages never arrive.
* The Redis client runs health checks every 5 s with TCP keepalive, so a half-open connection fails, rather than
  leaving the subscription silently frozen while the cache reports itself connected.

## WebSocket `/ws/quotes`

JSON text frames.

**Client → server**

| Message | Effect |
|---|---|
| `{"op":"subscribe","symbols":["EURUSD","XAUUSD"]}` | Adds symbols (max 200 per connection). A snapshot of each follows immediately |
| `{"op":"unsubscribe","symbols":["XAUUSD"]}` | Removes symbols |
| `{"op":"ping","id":1}` | Replies with `pong` (for the terminal's latency indicator) |

**Server → client**

```json
{"t":"welcome","group":"STANDARD-USD","symbols":["EURUSD","GBPUSD", "..."]}
{"t":"subscribed","symbols":["EURUSD","XAUUSD"],"rejected":["BTCUSD"]}
{"t":"q","q":[{"s":"EURUSD","b":"1.07995","a":"1.08007","h":"1.08300","l":"1.07900","sp":12,"t":1764300000123,"st":"OK"}]}
{"t":"pong","id":1,"ts":1764300000456}
{"t":"error","code":"BAD_REQUEST","msg":"..."}
```

| Field | Meaning |
|---|---|
| `b`, `a`, `h`, `l` | Bid, ask, day high, day low, with group markup applied |
| `sp` | Spread in points |
| `t` | Source tick time (UTC ms) |
| `st` | Status: `OK`, `SUSPECT` or `STALE` |

The terminal should grey out or disable trading for any symbol whose `st` isn't `OK`. A status change is pushed even
when the price doesn't move.

**Flow control.** Each client keeps only the latest entry per symbol and receives one batched `q` frame at most every
`KT5_WS_FLUSH_MS` (100 ms), i.e. ≤ 10 updates/s per symbol, however fast the feed is. A client that can't accept a frame
within `KT5_WS_SEND_TIMEOUT_S` (10 s) is disconnected, and it can't slow down other clients. Bad requests get an `error`
frame, not a disconnect.

**Limits.** At most `KT5_WS_MAX_CONNECTIONS` (5,000) clients per API process; extra clients get
`{"t":"error","code":"BUSY"}` and close code 1013. Client messages over 16 KB are refused. Run uvicorn with
`--ws-max-size 65536`, because uvicorn's default allows 16 MB frames. Origin checks and per-user limits arrive with
authentication in Phase D.

## REST

| Endpoint | Returns |
|---|---|
| `GET /api/v1/market/symbols` | `[{"symbol","description","digits"}]` for the display group, in display order |
| `GET /api/v1/market/quotes?symbols=EURUSD,XAUUSD` | `{"group","connected","q":[…same entries as WS…]}` (all symbols if omitted; max 200) |
| `GET /health` | `{"status":"ok","quotes_live":true}`. `quotes_live` is false while the cache has no Redis subscription |
