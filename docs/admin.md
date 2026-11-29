# KT5 Back Office (Phase I)

Staff sign in to the web app and press **Back office**. Code: `backend/app/api/admin*.py`, `frontend/src/admin/`.
The server enforces every rule below; the UI only reflects it.

## Roles

| Role | Read | Money, settings, forced closes |
|---|---|---|
| CLIENT | — | — |
| DEALER, RISK_MANAGER | ✓ | — |
| ADMIN | ✓ | ✓ (can't manage administrators) |
| SUPERADMIN | ✓ | ✓ |

Create the first administrator with `python -m app.cli create-admin you@example.com`. The dev stack also seeds a local
one (see `backend/scripts/dev_seed.json`).

## Safety rules

* **No self-dealing:** nobody can post money to, reverse entries on, force-close positions on, or change settings of
  an account they own (`SELF_DEALING`).
* **Money needs a reason:** a comment and a client-generated `request_id`. Retrying the same request posts nothing
  twice; reusing the id for something else is `IDEMPOTENCY_CONFLICT`.
* **Audited:** every change writes an audit row, with before/after values, in the same transaction.
* **Live prices for money:** a withdrawal with open positions is refused unless every position has a live price.
* **Suspended or closed users don't trade:** their pending orders are rejected when triggered. SL/TP and stop-out on
  open positions keep working. An order already being filled at the instant of suspension can still complete.
* **No approving yourself:** nobody can change their own role, status or KYC status.
* **Closing an account** needs zero balance and credit, no open positions and no pending orders (`ACCOUNT_NOT_EMPTY`).
  Nothing can then be posted to it, including reversals (`ACCOUNT_CLOSED`); reopen it first.
* **A symbol in use can't be deactivated** (`SYMBOL_IN_USE`). Set it to `CLOSE_ONLY` and wait.
* **Digits, contract size and a group's lot size aren't editable:** open positions were booked against them.
  The contract size follows the MT5 feed, only while the symbol has no open position or pending order.
  A cent lot is 0.01 of a standard lot; exposure is shown in standard lots.
* Spread markup is capped at 5,000 points.

## Screens and endpoints (`/api/v1/admin/…`)

| Screen | Endpoints |
|---|---|
| Overview: counts, ledger check, client funds, house ledger, accounts at risk, exposure, risk events | `GET overview`, `GET risk/accounts`, `risk/exposure`, `risk/events` |
| Clients: search, account detail, money, leverage, trading on/off, force close, reverse; user status/KYC/role | `GET accounts`, `GET accounts/{login}`, `POST accounts/{login}/money`, `POST …/ledger/{entry}/reverse`, `POST …/positions/{ticket}/close`, `PATCH accounts/{login}`, `GET/PATCH users` |
| Symbols: spreads, trade mode, lot rules, swaps, stale and spike settings | `GET instruments`, `PATCH instruments/{id}` |
| Groups & limits: leverage, margin levels, commission, protection; per-group symbol overrides; exposure limits | `GET groups`, `PATCH groups/{id}`, `PUT/DELETE groups/{gid}/symbols/{iid}`, `GET/PUT limits`, `DELETE limits/{id}` |
| Price feed: bridge health, raw quotes, feed events | `GET bridge` |
| Audit log | `GET audit?entity_type&entity_id&before_id` |

Money operations: `deposit` and `withdraw` are in **USD** (a cent account receives 100 USC per USD);
`credit_in`, `credit_out`, `adjust_add`, `adjust_remove` are in the account's currency.

A bridge source shows `NOT_RESPONDING` when the database still says connected but heartbeats have stopped (for
example, after a gateway crash).

## When settings take effect

| Change | Delay |
|---|---|
| Spread markup, minimum spread, symbol enabled | within `KT5_PRICING_REFRESH_S` (5 s), in each process |
| Trade mode, lot rules, swaps, group conditions, exposure limits | the next request |
| Stale time, spike filter, feed symbol name | the gateway, within 30 s |

## Cautions

These are allowed but can hit open positions at once; the UI warns before saving:
* widening a spread (stop-losses and stop-outs);
* raising margin-call or stop-out levels;
* removing funds or credit with an adjustment or reversal (only the balance and credit floors are checked, not free
  margin).

Lowering a group's maximum leverage doesn't change existing accounts' leverage.

## Not included

* Creating or rotating bridge API keys (use `python -m app.gateway.cli`).
* Creating groups or symbols, and editing trading sessions and leverage tiers.
* Two-person approval for money operations.
