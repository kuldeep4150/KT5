# KT5 Finance Library & Ledger Service (Phase E)

Code: `backend/app/finance/` (pure Decimal, no IO), `app/services/ledger.py`, `app/services/account_state.py`.
Formulas and the chart of accounts: [architecture.md](architecture.md) §5–6.

## Arithmetic rules

* No floats anywhere. Inputs and outputs are `Decimal`.
* Compute at full precision and quantize only final **money** amounts: 2 dp, `ROUND_HALF_EVEN` (unbiased over
  many trades). Margin and profit are rounded per position; equity is the sum of those rounded values.
* Amounts **entered by people** (deposits, withdrawals, credit, adjustments) must be positive with at most 2 decimals,
  and at most 1,000,000,000,000.00 per operation. That ceiling is well inside `NUMERIC(18,2)` even after a cent
  account's ×100. `10.005` is **rejected, never rounded**: rounding would create or destroy a fraction of a cent nobody
  asked for.
* A conversion rate that isn't available returns `None`, and the caller refuses the operation. Rates are never guessed.

## FX conversion (`finance/fx.py`)

Used for margin (margin currency → account currency) and P&L (profit currency → account currency). Rates are the
feed's **raw mid** prices, before markup: conversion values the house's own exposure, so it shouldn't carry the client
spread. Resolution order: same currency → direct pair → inverse pair → via USD. **USC** isn't traded; it's USD × 100
at the edges.

A **STALE** conversion quote is refused (`LiveRates`, default). Margin or P&L for a JPY instrument must never come from
a USDJPY price that stopped hours ago, even when the traded symbol itself is live. Only display uses
`LiveRates(allow_stale=True)` (`MarketServices.display_rates`), so the terminal still shows weekend P&L at the last
price.

## Calculations (`finance/calc.py`)

| Function | Result |
|---|---|
| `margin_required(spec, lots, price, leverage, ccy, rates)` | FOREX: `lots × contract / leverage × margin_rate`; CFD: `… × price`; converted; 2 dp |
| `profit_in_account_ccy(side, lots, spec, open, close, ccy, rates)` | `(close − open) × lots × contract`, sign-flipped for SELL; converted; 2 dp |
| `open_price` / `close_price` | BUY opens at ask and closes at bid; SELL the reverse |
| `effective_leverage(account, tiers, instrument, notional_usd)` | `min(account, tier)`. Instrument-specific tiers replace the all-instrument ones |
| `validate_volume(lots, spec)` | `VOLUME_TOO_SMALL` / `VOLUME_TOO_LARGE` / `VOLUME_STEP` |
| `account_state(...)` | balance, credit, floating, swap, equity, margin, free margin, margin level, per-position values |

`AccountState.complete` is **false** if any open position couldn't be priced. Equity is then partial, and every money
or risk decision (withdrawal, stop-out) must refuse rather than act on it.

## Ledger service (`services/ledger.py`)

The only code that moves money. Every operation:
1. **locks the trading account row**, so operations on one account are serialized and "enough funds?" checks can't
   race (10 parallel $30 withdrawals from $100 → exactly 3 succeed);
2. writes **one balanced journal entry**, which the database also enforces;
3. is **idempotent**: a repeated `idempotency_key` returns the original entry and posts nothing, but **only for a
   true replay**: the same operation, account and postings. A key reused for anything else is
   `409 IDEMPOTENCY_CONFLICT`. Without that check, a withdrawal from account B reusing account A's deposit key would
   "succeed" without moving any money. A true withdrawal replay still succeeds after the funds are gone; funds are
   checked only for new postings.

| Operation | Postings (client view) | Checks |
|---|---|---|
| `deposit(login, amount_usd)` | Cash → client balance. **Cent:** cash USD → FX(USD); FX(USC) → client ×100 | amount format |
| `withdraw(login, amount_usd, state)` | Reverse of deposit | ≤ balance (credit is never withdrawable). With open positions: all priced, ≤ free margin, margin level stays ≥ the group's margin-call level |
| `credit_in` / `credit_out` | Credit facility ↔ client credit | out ≤ credit |
| `post_trade_result(login, deal, profit, commission, swap)` | P&L ↔ trading P&L, commission → house, swap ↔ house swap; one entry keyed `deal:<ticket>` | amounts already 2 dp |
| `reset_negative_balance(login)` | House absorbs a negative balance | balance < 0, no open positions, group has NBP; keyed on the account version, so it runs once per state |
| `adjust(login, amount, credit_client)` | ↔ house adjustment | debit ≤ balance |
| `reverse(entry_id)` | Mirror image, `reverses_entry_id` set | once per entry; reversals and trade results can't be reversed; result can't make balance or credit negative |

Deposit and withdrawal amounts are in **USD** (real money). Credit, adjustments and trade results are in the
**account's** currency.

## Endpoints (owner only; another user's account → 404)

| Endpoint | Returns |
|---|---|
| `GET /api/v1/accounts/{login}/state` | The terminal's summary bar, priced with the account's own group: `balance, credit, floating, swap, equity, margin, free_margin, margin_level` (null without margin), `complete`, per-position `price_current` / `profit` |
| `GET /api/v1/accounts/{login}/ledger?limit&offset` | Money history, newest first: `entry_type, ledger (BALANCE/CREDIT), amount, balance_after, reference` |

Admin money operations (deposit, credit, adjustment, reversal screens) are Phase I. They call these service functions.

## Lot size

Each group has a `lot_multiplier`: the size of one lot in standard lots. Standard is `1`, Cent is `0.01`, so a cent
account's contract is `instrument.contract_size × 0.01` (EURUSD 1,000 EUR, XAUUSD 1 oz with the seeded contracts).
The instrument's contract size follows the connected MT5 feed (see
[bridge-protocol.md](bridge-protocol.md)); the seeded value is used until a bridge reports one.

| Measured in the account's own lots | Scaled by the multiplier |
|---|---|
| order volume, minimum / maximum / step | margin, profit, margin re-pricing |
| `commission_per_lot` and `MONEY_PER_LOT` swaps (amounts in account currency, so a USC amount is already 1/100) | `POINTS` swaps |
| per-position, per-account and open-position limits | leverage tiers (by USD notional) |
| | the house net limit and the back office exposure view, in **standard** lots |

The multiplier isn't editable: positions are booked against it. Migration `0005` refuses to run while a cent account
holds open positions or pending orders. `/api/v1/market/specs` lists the standard contract size.
