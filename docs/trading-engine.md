# KT5 Trading Engine (Phase F)

B-book execution in **hedging mode**. Code: `backend/app/engine/` (`rules.py` pure rules, `service.py` engine,
`worker.py` SL/TP + pending trigger worker) and `app/api/trading.py`.

## Execution model

* **Prices:** only `PriceService.executable()` (Phase C). The quote must be live, not SUSPECT or STALE, and in the
  account's **group pricing**. The client is filled at exactly what their terminal shows.
* **Fills at the current quote:**

  | Action | Fills at |
  |---|---|
  | open BUY | ask |
  | open SELL | bid |
  | close BUY | bid |
  | close SELL | ask |

  A triggered **SL or TP fills at its set level (guaranteed)**, even if the market gapped past it: the company carries
  the difference, and a client can profit from this around news or a market opening. The
  quote that triggered it is stored in `deals.quote_bid`/`quote_ask`, so the exposure can be measured.
  With `KT5_RUN_WORKERS=true` (the worker inside the web service) a level reached only for a moment also closes: every
  received price is kept until checked, and counts if it arrived at least 1 s after the level was set. The standalone
  worker sees only the current price. Neither can act on a price it never received (feed, Redis or server down).
  Triggered pending orders still fill at the **market price at trigger time**, with slippage against the trigger level
  in `deals.slippage_points` (positive = worse for the client). Stop-out closes at the market.
* **One transaction per request.** The API commits **before** it responds, so nothing is confirmed that isn't
  stored. Profit, commission and swap are booked through the ledger (Phase E) in the same transaction.
* **Hedging:** every fill opens a new position ticket. Closes target one ticket, partial closes reduce only that
  ticket, and nothing is netted.
* **Locks:** always the trading account row first, then the position or order row. Client requests, the trigger worker
  and (Phase G) stop-out serialize per account and can't deadlock.
  * A deterministic race test (two client closes plus the SL worker on one position) produces **exactly one** close.
  * With the locks removed, several closes went through. With the locks removed but `positions.version` kept,
    SQLAlchemy's optimistic check stops the double close but surfaces as a raw `StaleDataError`.
  * So the account lock is the real protection, and the version column is a backstop.
* **Rejections are recorded.** Once a request is accepted, the order row is written first. A business rejection sets it
  to `REJECTED` with `reject_code` and commits, so it shows in the client's order history. Malformed requests (422) are
  only answered, not recorded.
* **Idempotency:** a repeated `client_request_id` on the same account returns the original result (`replay: true`), or
  the original rejection. Reusing it for a different order is `409 IDEMPOTENCY_CONFLICT`. The terminal should send a
  fresh id per click. A retried **full** close (no `volume`) is matched on the position alone, because the position is
  already at 0 lots by the time the retry arrives.
* **Disabled symbols** (`group_symbols.enabled = false`) block **new exposure only**: no market orders, no new pending
  orders, and existing pending orders don't trigger. Open positions stay **closable**, their SL/TP can still be edited
  and **still fire**, and they're still valued for the account's equity. Without this, a disabled symbol would strand
  open positions, unprotected. (Phase G's stop-out uses the same closing path.)

## Checks on a new market order (in order)

1. The account is ACTIVE with `trade_allowed`, and the group is active (`ACCOUNT_DISABLED`, `TRADE_DISABLED`).
2. The instrument's `trade_mode` is FULL (`TRADE_MODE`; CLOSE_ONLY still allows closes).
3. Volume: min, max and step (`VOLUME_TOO_SMALL`, `VOLUME_TOO_LARGE`, `VOLUME_STEP`).
4. Prices on the instrument's grid (`INVALID_PRICE`, `INVALID_SL`, `INVALID_TP`).
5. An executable quote (`PRICE_STALE`, `PRICE_SUSPECT`, `SYMBOL_DISABLED`, `PRICING_ERROR`).
6. If the client sent the price they saw: adverse slippage ≤ `deviation` (default `instruments.max_deviation_points`),
   else `REQUOTE`. A better price is always accepted.
7. SL below and TP above the close price for a BUY (mirrored for a SELL), at least `stops_level_points` away.
8. **Margin:**
   * The margin needed is computed at the effective leverage: `min(account leverage, leverage tier)`, where the tier
     comes from the total notional on that instrument including this order.
   * The order is accepted only if `free margin − margin − commission ≥ 0`; otherwise `NOT_ENOUGH_MONEY`.
   * Other open positions are valued at their **last known** price, so one quiet symbol doesn't block trading in
     others. A position that can't be priced at all → `PRICE_UNAVAILABLE`.
   * Margin and profit conversion use only **live** FX rates (`CONVERSION_UNAVAILABLE`).

Each position holds its own full margin. Opposite hedged positions are **not** given reduced "hedged margin": that's
conservative, and can be added later as a group setting.

## Money per deal

| Deal | Ledger posting |
|---|---|
| IN | commission (group `commission_per_lot`, or a `group_symbols` override, × lots) |
| OUT | realized profit (profit currency → account currency at the live rate, stored in `deals.conversion_rate`), commission, and the closed share of accrued swap |

Partial close: margin and swap are reduced pro rata; `price_close` is the volume-weighted average of the OUT deals.

## Pending orders

| Type | Allowed price | Triggers when |
|---|---|---|
| BUY_LIMIT | `< ask − stops` | ask ≤ price |
| SELL_LIMIT | `> bid + stops` | bid ≥ price |
| BUY_STOP | `> ask + stops` | ask ≥ price |
| SELL_STOP | `< bid − stops` | bid ≤ price |

* SL/TP are validated against the order price.
* No margin is reserved while an order is pending. At trigger time the full margin check runs; if it fails, the order
  becomes `REJECTED: NOT_ENOUGH_MONEY` (MT5 behavior).
* If the market gapped through the order's own SL/TP, it's rejected rather than filled and instantly closed.
* `time_in_force`: GTC, DAY (expires at the next UTC midnight), or SPECIFIED (`expiration`). Expired orders are
  swept every second, **each in its own short transaction**, so a sweep never holds several accounts' locks at once.
* Modifications respect `freeze_level_points`.

## Trigger worker (`python -m app.engine.worker`, run one instance)

* On each live price change (conflated per symbol, at most every 20 ms), the database is asked, **per group at that
  group's price**, which positions have their SL/TP crossed and which pending orders their trigger crossed.
* SL/TP is evaluated on bid for BUY positions and on ask for SELL positions; SL wins a tie.
* Each candidate runs in its own transaction and is **re-checked under the account lock** against the current price.
  A second worker instance would therefore be harmless, just wasteful.
* Nothing triggers on a STALE or SUSPECT price, so a held spike can't fire stop-losses.
* The database is the source of truth: there's no in-memory index to drift. The queries use
  `ix_positions_open_by_instrument` and `ix_orders_active_pending`.

## API (`/api/v1/accounts/{login}/…`, owner only; anyone else's account → 404)

| Method & path | Purpose |
|---|---|
| `POST orders` | `{symbol, type, volume, price?, sl?, tp?, deviation?, time_in_force?, expiration?, client_request_id?, comment?}` → `{order_ticket, state, position_ticket, deal_ticket, price, slippage_points, profit, balance, replay}` |
| `GET orders?active=true\|false` | pending orders / order history including rejections |
| `PATCH orders/{ticket}` | modify a pending order: `{price, sl, tp}` |
| `DELETE orders/{ticket}` | cancel a pending order |
| `GET positions` | open positions with live `price_current` and `profit` |
| `PATCH positions/{ticket}` | `{sl, tp}`; null removes a level |
| `POST positions/{ticket}/close` | `{volume?, price?, deviation?, client_request_id?}`; a smaller volume = partial close |
| `GET deals` | executions, newest first |

Prices are returned at the instrument's digits.

## Not in this phase

* Swap rollover, stop-out, margin recalculation as rates move, and exposure limits: **Phase G** (risk engine).
* Pushing executions to the terminal over the WebSocket: not built. The web terminal polls account data every
  second (see [web-terminal.md](web-terminal.md)).
