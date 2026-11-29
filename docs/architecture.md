# KT5 Architecture Specification (Phase A)

Status: **Phase A complete**: schema, migrations and project structure.
Later phases build on the invariants defined here. Change them only through a reviewed migration.

---

## 1. System overview

```
 ┌──────────────────────┐   TCP/WS (framed JSON, API key, seq#)   ┌─────────────────────────────┐
 │ Windows VM           │ ──────────────────────────────────────▶ │ Market Gateway (FastAPI)    │
 │ MT5 terminal         │   ticks, heartbeats, symbol specs        │  validate → markup → cache  │
 │ KT5_PRICE_BRIDGE.mq5 │   (READ-ONLY: nothing flows back)        │  stale detector             │
 └──────────────────────┘                                          └──────┬──────────────┬───────┘
                                                                          │ SET latest   │ PUBLISH
                                                                          ▼              ▼
                                                                   ┌─────────────────────────┐
                                                                   │ Redis                   │
                                                                   │  q:{symbol} latest quote│
                                                                   │  ch:ticks pub/sub       │
                                                                   └──┬───────────┬──────────┘
                                         read latest quote            │           │ subscribe
                     ┌────────────────────────────────────────────────┘           ▼
 ┌───────────────────┴─────────┐   ┌────────────────────────┐        ┌─────────────────────────┐
 │ Trading Engine (B-Book)     │   │ Risk Worker            │        │ WS Hub (FastAPI)        │──▶ Web Terminal
 │ market / pending / close    │   │ SL/TP, pending trigger,│        │ ticks, account updates, │    (React)
 │ hedging position manager    │   │ margin call, stop-out  │        │ execution events        │
 └───────────┬─────────────────┘   └───────────┬────────────┘        └─────────────────────────┘
             │  single DB transaction per trade action  │
             ▼                                          ▼
 ┌──────────────────────────────────────────────────────────────────┐
 │ PostgreSQL: orders · deals · positions · ledger (append-only)  │
 └──────────────────────────────────────────────────────────────────┘
```

Processes (each a separate container in production, see [deployment.md](deployment.md)):

| Process | Responsibility |
|---|---|
| `gateway` | Bridge ingestion, tick validation, Redis latest-quote writes, tick persistence (batched), bar aggregation |
| `api` | REST (auth, accounts, trading requests, history, admin) + WebSocket hub |
| `engine` | Executes trade requests. A library inside `api` and the workers, not a process of its own |
| `trigger` | One instance: SL/TP, pending-order triggers, expirations |
| `risk` | One instance: margin call, stop-out, swaps rollover |
| `maintenance` | One instance: ledger check, deletes expired tokens and old ticks |

---

## 2. Fixed decisions → schema consequences

| Decision | Enforced by |
|---|---|
| External MT5 is a read-only feed | No outbound order path exists. `bridge_sources` stores only feed identity and health |
| B-book: Buy@Ask, Sell@Bid; close Buy@Bid, close Sell@Ask | Engine rule. Every `deals` row stores `quote_bid/quote_ask/quote_sequence/quote_source_ts` used for the fill, so every price is auditable |
| Slippage measured | `deals.price_requested`, `deals.slippage_points` (positive = adverse to client) |
| No confirmation before commit | Engine returns a fill only after `COMMIT` succeeds. `orders.client_request_id` is unique per account, which makes retries idempotent |
| Hedging only | `positions` has **no** `UNIQUE(account_login, instrument_id)`. CLOSE orders must carry `position_ticket` (`ck_orders_close_targets_position`). A partial close reduces `positions.volume` on that ticket only |
| Standard=USD, Cent=USC | `ck_*_type_currency` on `account_groups` and `trading_accounts` |
| No floating point | All money/price/volume columns are `NUMERIC`. `tests/test_schema_static.py` fails if a `Float` column appears |
| Immutable double-entry ledger | DB triggers, see §5 |

---

## 3. Entity model

```
users 1─* trading_accounts *─1 account_groups 1─* leverage_tiers
                │                    └─* group_symbols *─1 instruments 1─* instrument_sessions
                │
                ├─* orders ──(CLOSE: position_ticket)──▶ positions
                │     │ 1                                   ▲ 1
                │     └─* deals ─────(position_ticket)──────┘
                │           └── journal_entry_id ──▶ journal_entries 1─* journal_lines *─1 ledger_accounts
                ├─* positions ── opening_order_ticket ──▶ orders (1:1)
                │       └─* position_events
                ├─* risk_events
                └─2 ledger_accounts (CLIENT_BALANCE, CLIENT_CREDIT)

bridge_sources 1─* bridge_events ; 1─* ticks ; instruments 1─* bars
audit_log, exposure_limits, refresh_tokens
```

### Tickets
Separate identity sequences with disjoint ranges, so a ticket number alone identifies the entity type:

| Entity | Start |
|---|---|
| trading_accounts.login | 1,000,001 |
| deals.ticket | 30,000,001 |
| orders.ticket | 50,000,001 |
| positions.ticket | 80,000,001 |

Identities are `GENERATED BY DEFAULT`. The engine may pre-allocate a deal ticket with
`nextval(pg_get_serial_sequence('deals','ticket'))` so the journal entry can reference
`DEAL:<ticket>` and the deal can carry `journal_entry_id`. Deals are immutable, so neither row can be
back-filled after insert.

### Order lifecycle
```
market:  STARTED ──▶ FILLED | REJECTED
pending: STARTED ──▶ PLACED ──▶ FILLED | CANCELED | EXPIRED | REJECTED
```
`orders.action = OPEN | CLOSE`. Pending types (`*_LIMIT`, `*_STOP`) are always OPEN and require `price_trigger`.
SL/TP hits create a CLOSE order with `reason = SL|TP`. Stop-out creates CLOSE orders with `reason = STOP_OUT`.

### Position lifecycle
`OPEN (volume > 0)` → partial closes reduce `volume` and accumulate `realized_profit` → `CLOSED (volume = 0, closed_at set)`.
`margin` is the margin held for that ticket in account currency. The risk worker recomputes it as cross rates move.
`version` is SQLAlchemy's optimistic-lock column.

---

## 4. Concurrency model

* **One lock per account.** Every money-affecting action begins with
  `SELECT … FROM trading_accounts WHERE login = :l FOR UPDATE`. Orders, deals, positions and journal lines for
  that account are written in the same transaction. Two actions on one account therefore never interleave, and
  actions on different accounts never block each other.
* **No hot house rows.** House ledger accounts deliberately hold no running balance (it would serialize
  every trade on the platform on one row). House balances come from `v_ledger_account_balances`.
* **Risk worker** takes the same account lock before liquidating, so a client close and a stop-out on the same
  ticket cannot both succeed. The loser sees `volume = 0` / `status = CLOSED` and aborts.

---

## 5. Ledger

### Chart of accounts
Per trading account (created with the account):

| Code | Kind | Purpose |
|---|---|---|
| `CLIENT:{login}:CLIENT_BALANCE` | LIABILITY | Withdrawable balance owed to client |
| `CLIENT:{login}:CLIENT_CREDIT` | LIABILITY | Credit/bonus (non-withdrawable; counts in equity) |

House accounts, one of each per currency (USD and USC), seeded by migration 0002:

| Code | Kind |
|---|---|
| `HOUSE:{ccy}:CASH` | ASSET |
| `HOUSE:{ccy}:CREDIT_FACILITY` | EXPENSE |
| `HOUSE:{ccy}:TRADING_PNL` | INCOME |
| `HOUSE:{ccy}:COMMISSION` | INCOME |
| `HOUSE:{ccy}:SWAP` | INCOME |
| `HOUSE:{ccy}:NEGATIVE_BALANCE` | EXPENSE |
| `HOUSE:{ccy}:ADJUSTMENT` | EQUITY |
| `HOUSE:{ccy}:FX_CONVERSION` | EQUITY |

### Standard postings

| Event | Debit | Credit |
|---|---|---|
| Deposit 1,000 USD | HOUSE:USD:CASH 1000 | CLIENT_BALANCE 1000 |
| Withdrawal 200 | CLIENT_BALANCE 200 | HOUSE:USD:CASH 200 |
| Client closes +50 profit | HOUSE:TRADING_PNL 50 | CLIENT_BALANCE 50 |
| Client closes −30 loss | CLIENT_BALANCE 30 | HOUSE:TRADING_PNL 30 |
| Commission 7 (charged on the IN deal) | CLIENT_BALANCE 7 | HOUSE:COMMISSION 7 |
| Swap −2 realized on the OUT deal | CLIENT_BALANCE 2 | HOUSE:SWAP 2 |
| Credit bonus 100 | HOUSE:CREDIT_FACILITY 100 | CLIENT_CREDIT 100 |
| Negative balance −40 reset (NBP) | HOUSE:NEGATIVE_BALANCE 40 | CLIENT_BALANCE 40 |
| $10 into a **cent** account | HOUSE:USD:CASH 10 (USD) · HOUSE:USC:FX_CONVERSION 1000 (USC) | HOUSE:USD:FX_CONVERSION 10 (USD) · CLIENT_BALANCE 1000 (USC) |

Cent conversion is fixed: **100 USC = 1 USD**. Entries must balance *per currency*, so USD↔USC always passes through
the FX_CONVERSION pair.

### Database-enforced invariants (migration 0001)

| # | Rule | Mechanism |
|---|---|---|
| L1 | `journal_entries`, `journal_lines`, `deals`, `position_events`, `risk_events`, `audit_log` are append-only | `kt5_forbid_mutation` BEFORE UPDATE/DELETE/TRUNCATE |
| L2 | Each entry has ≥ 2 lines and Σdebit = Σcredit per currency | Deferred constraint triggers on both tables, checked at COMMIT |
| L3 | Line currency = ledger account currency | `kt5_ledger_check_line` BEFORE INSERT |
| L4 | A line is one-sided and positive | `ck_journal_lines_one_sided_positive` |
| L5 | `trading_accounts.balance/credit` change only via postings | `kt5_ledger_apply_line` updates them, and `kt5_guard_account_projection` rejects direct writes (`pg_trigger_depth() < 2`) and non-zero inserts |
| L6 | Credit never negative | `ck_trading_accounts_credit_nonneg` |
| L7 | Idempotent postings | `journal_entries.idempotency_key` UNIQUE |
| L8 | Corrections are reversals, not edits | `journal_entries.reverses_entry_id` (unique: an entry can be reversed once) |

Reconciliation: `SELECT * FROM v_account_balance_drift` must always return zero rows. Run it as a health check.

L5 protects against application bugs, not a hostile DBA. In production, the app role should get only
`INSERT`/`SELECT` on the ledger tables, and the migration role owns the triggers.

---

## 6. Financial arithmetic (Phase E contract)

All in `Decimal`, quantized only at persistence/display boundaries:

* Floating P&L (profit ccy) = `(close_price − open_price) × lots × contract_size` × (+1 BUY / −1 SELL), where
  close_price = Bid for BUY and Ask for SELL. It is converted to account currency at the current rate (`deals.conversion_rate` records it on close).
  USC accounts multiply the USD figure by 100.
* Margin (FOREX mode) = `lots × contract_size / leverage × margin_rate`, in margin currency, then converted to account currency.
* Margin (CFD mode, e.g. XAUUSD) = `lots × contract_size × price / leverage × margin_rate`.
* Effective leverage = `min(account.leverage, applicable leverage_tiers.max_leverage)`.
* Equity = Balance + Credit + Σ open positions (floating P&L + `positions.swap`)
* **Swap and commission are each counted exactly once:**
  * *Commission* is posted to the ledger on the deal that incurs it (IN, and OUT if the group charges both
    sides). It is already in Balance, so it is **not** added to equity again. `positions.commission` is only an
    informational running total.
  * *Swap* accrues on the position at daily rollover (`positions.swap` + a `SWAP_CHARGED` position event),
    with **no ledger posting**. It reaches the ledger only on the OUT deal (pro-rata on partial closes) as
    `deals.swap`. Until then it counts in equity through the formula above.
* Free Margin = Equity − Used Margin
* Margin Level % = Equity / Used Margin × 100, and **undefined (NULL)** when Used Margin = 0.
* Rounding: `ROUND_HALF_EVEN` to 2 dp for money, and to `instrument.digits` for prices.

---

## 7. Market data contract (Phase B/C)

The wire protocol, validation rules and Redis outputs are specified in [bridge-protocol.md](bridge-protocol.md).
Gateway code is in `backend/app/gateway/` (`python -m app.gateway`).

* Tick validity: `bid > 0`, `ask ≥ bid`, at most `digits` decimals, `sequence` strictly increasing per connection, and
  tick age ≤ 5 s / ≤ 1 s in the future. A failed tick is dropped and recorded in `bridge_events`
  (`INVALID_TICK` rate-limited, `SEQUENCE_GAP`).
* Symbol specs from the feed are **compared, never applied**. A difference is recorded as a `SYMBOL_SPEC` event.
* Live path: validate → Redis `HSET` + `PUBLISH` (awaited). Off the live path: tick rows and bridge health go to
  Postgres through bounded in-memory queues, so a slow database never delays prices.
* Markup: client quote = raw ± (`spread_markup_points` / 2 × point), then widened to at least `min_spread_points`.
  Group overrides come from `group_symbols`.
* Stale: no valid tick for `instrument.stale_after_ms` (default 3000) means the symbol is STALE. Market orders are rejected
  with `reject_code = PRICE_STALE`, and SL/TP/stop-out evaluation pauses for that symbol. When the bridge disconnects,
  every symbol goes STALE at once. The EA's refresh items keep quiet symbols alive only while the terminal is connected,
  the quote session is open and the last real tick is < 30 s old.
* Spike filter: a jump larger than `instruments.max_tick_jump_pct` is held, and the symbol is **SUSPECT**, until
  `spike_confirm_ticks` real ticks confirm it or the price returns. See [bridge-protocol.md](bridge-protocol.md#spike-filter-gateway).
* **Execution contract (Phase F/G):** trade, and evaluate SL/TP/stop-out, only when the quote status is `OK`
  (not `SUSPECT`, not `STALE`) **and** `now − rts ≤ stale_after_ms`. Otherwise reject with `PRICE_STALE` /
  `PRICE_SUSPECT`, or pause the evaluation.
* Distribution and the engine's price gate (Phase C): see [market-data-api.md](market-data-api.md).
* `ticks` grows fast. `maintenance` deletes ticks older than `KT5_TICK_RETENTION_DAYS` (90). At higher volume,
  convert it to a monthly range-partitioned table (or a TimescaleDB hypertable) on `received_at`; not done. `bars` keeps M1 as the base and the aggregator materializes the higher timeframes.

---

## 8. Repository layout

```
KT5/
├─ docs/architecture.md          ← this file
├─ backend/
│  ├─ app/
│  │  ├─ core/config.py          settings (env prefix KT5_)
│  │  ├─ db/base.py              Base, naming convention, NUMERIC types, enum helper
│  │  ├─ db/session.py           async engine/session
│  │  ├─ models/                 enums, user, account, instrument, market, trading, ledger, risk
│  │  ├─ api/                    (Phase D+)
│  │  └─ main.py                 FastAPI app
│  ├─ alembic/versions/
│  │  ├─ 0001_initial_schema.py  tables + triggers + views
│  │  └─ 0002_seed_reference_data.py  groups, house ledgers, 8 instruments
│  ├─ scripts/render_initial_schema.py
│  └─ tests/                     static schema tests + DB invariant tests
├─ bridge/                       KT5_PRICE_BRIDGE.mq5 (+ README)
├─ backend/app/gateway/          market gateway (python -m app.gateway), cli, protocol, validator
├─ frontend/                     (Phase H) React terminal
└─ infra/docker-compose.dev.yml  Postgres 17 + Redis 7
```
