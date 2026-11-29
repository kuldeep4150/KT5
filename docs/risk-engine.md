# KT5 Risk Engine (Phase G)

Code: `backend/app/risk/` (`policy.py` pure rules, `service.py`, `worker.py`), exposure and session checks in the
engine (`app/engine/service.py`), admin views in `app/api/admin_risk.py`.
Run: `python -m app.risk.worker` (one instance; a second is safe but wasteful).

## Principles

* **Same lock as trading.** Every risk action takes the trading-account lock, then works through the engine's normal
  closing path. A stop-out therefore can't race a client close or an SL: deterministic race tests confirm one close
  per ticket.
* **Valuation:** an open position is valued at its **live** price, or else at its last known price, so a quiet symbol
  doesn't hide losses elsewhere. **Only positions with a live price are ever closed.** Equity that can't be computed
  never triggers a liquidation.
* **Spikes can't stop anyone out.** Held spike prices are SUSPECT, and the risk engine never trades on them. Live
  test: 9 glitches at 10% of price, with the account at about 55% margin level, produced no stop-out.

## Margin call and stop-out (every `KT5_RISK_INTERVAL_MS`, 500)

| Margin level | Action |
|---|---|
| < group `margin_call_level` (100%) | `trading_accounts.margin_call_active = true`; a `MARGIN_CALL` risk event, once per transition (`MARGIN_CALL_CLEARED` on recovery). Exposed as `margin_call` on `GET /accounts/{login}/state` |
| < group `stop_out_level` (50%) | **Stop-out:** close the **largest losing position** first (tie: largest margin; with no losers, still close one), one position per transaction. Re-evaluate under lock after every close and stop as soon as the level is back ≥ stop-out. Events: `STOP_OUT` once, then `LIQUIDATION` per position, each with a balance/equity/margin snapshot |

Whenever **nothing is open and the balance is negative** — after a stop-out, *or* after a client closes a loser while
bonus credit kept the account above stop-out (every risk pass checks for this):
1. **Credit is forfeited** when the group's `forfeit_credit_on_stop_out` is true (the default; migration 0004). It
   applies whenever protection kicks in, not only after a worker stop-out, so the client can't keep trading on house
   credit while owing money.
2. **Negative balance protection** resets the balance to 0 against `HOUSE:…:NEGATIVE_BALANCE` (`NEGATIVE_BALANCE_RESET`
   event).

Live test: an account pushed to about 45% was liquidated **459 ms** later (risk pass every 200 ms).

## Exposure limits (`exposure_limits`, checked at fill time: market orders and triggered pending orders)

The most specific active row wins, as a whole: (group, instrument) > (group, any) > (any, instrument) > (any, any).

| Limit | Meaning |
|---|---|
| `max_position_lots` | size of one new position |
| `max_account_gross_lots` | the account's open lots on the symbol, including this order |
| `max_open_positions` | the account's open positions, all symbols |
| `max_house_net_lots` | in **standard** lots (a cent lot counts 0.01): the B-book's net exposure on the symbol, across all accounts (the row's group if set). An order may not push the absolute net beyond the limit; orders that **reduce** it are always accepted |

The house check takes a per-instrument **advisory lock**, taken after the account lock; nothing holding it waits for an
account lock. Without it, two clients on different accounts could each pass the check concurrently and jointly breach
the limit. The deterministic test fails every time without the lock and passes with it. A breach rejects the order
with `EXPOSURE_LIMIT`, recorded like any other rejection.

## Trading sessions

`instrument_sessions` rows (UTC, ISO weekday) are enforced on new orders and pending placement: outside a window →
`MARKET_CLOSED`. **Pending orders don't trigger outside a session**; they wait for the next one. An instrument with no
rows is always open, although stale quotes still block trading. Closes, SL/TP and stop-out are allowed whenever there's
a live price, because they protect.

## Swaps (every minute: due rollovers, catching up 3 days after downtime)

* Rollover at `KT5_SWAP_ROLLOVER_HOUR_UTC` (22). There's no rollover on Saturday or Sunday, and those days are skipped
  before any query or lock. (Before the review fix, each weekend catch-up pass locked every account with an open
  position, every minute.) The instrument's `triple_swap_day` (3 = Wednesday) charges 3 days to cover the weekend.
* `POINTS`: `swap × point × contract × lots` in the profit currency, converted to the account currency.
  `MONEY_PER_LOT`: `swap × lots` in the account currency. `group_symbols.swap_long` / `swap_short` override the
  instrument's.
* Only positions open **at** the rollover instant are charged.
* `swap_charges (position, day)` has a primary key, so a rerun can **never** charge a night twice.
* Swap **accrues** on `positions.swap` (counted in equity) and reaches the balance on the OUT deal (Phase E policy).

## Margin re-pricing (every `KT5_MARGIN_RECALC_INTERVAL_S`, 60)

Held margin moves with the margin currency's rate (EUR margin as EURUSD moves) and, for CFDs, with price. Each open
position's `margin` is recomputed with live prices, live rates and the current leverage tier. Positions without a live
price keep their margin.

## Admin views (staff)

| Endpoint | Returns |
|---|---|
| `GET /api/v1/admin/risk/accounts` | accounts with open positions, lowest margin level first: equity, margin, free margin, level, flags, unpriced symbols |
| `GET /api/v1/admin/risk/exposure` | per symbol, in standard lots: clients' buy/sell, net, and `house_net_lots` (the opposite) |
| `GET /api/v1/admin/risk/events?login=` | margin calls, stop-outs, liquidations and NBP resets, with snapshots |

## Known limits

* Each pass evaluates every account with open positions (a few queries each). That's fine for thousands of accounts. A
  larger book should evaluate only accounts holding the symbols that just moved.
* The first swap catch-up after deploying charges the last 3 nights for positions that were open then.

## Failures

Each account is processed on its own. If one raises (corrupt data, a database error in its transaction), it is skipped
and logged (once a minute per account and step) and the pass continues with the rest. A failure while recording a
margin call doesn't cancel that account's stop-out. While anything is being skipped the worker's heartbeat stops, so it
shows as unhealthy. A skipped account is also missing from the back office's accounts-at-risk list; a swap that keeps
failing is retried for the three most recent rollover days only.
