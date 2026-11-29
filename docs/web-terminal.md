# KT5 Web Terminal (Phase H)

React 18 + TypeScript + Vite + Tailwind + Zustand + TradingView Lightweight Charts. Code in `frontend/`.

## Run it locally

PostgreSQL is required (default `127.0.0.1:5433`, override with `KT5_DEV_DATABASE_URL`). Redis isn't: the dev
stack uses an in-memory stand-in.

```powershell
backend\.venv\Scripts\python.exe backend\scripts\dev_stack.py
```

```powershell
npm --prefix frontend run dev
```

Open http://127.0.0.1:5173. The demo login is in `backend/scripts/dev_seed.json`.

The dev stack runs the gateway, a simulated price bridge, the API and both workers in one process. It creates the
`kt5_dev` database (it refuses a database name that doesn't end in `_dev`). **Each start replaces the chart history
with new synthetic bars**; accounts and trades persist.

Checks: `npm --prefix frontend test`, `npm --prefix frontend run build`.

## Screen

| Area | Behaviour |
|---|---|
| Top bar | Account selector, balance, equity, floating P/L, margin-call badge, connection state and ping, New Order (F9) |
| Market Watch | Bid/Ask flash on change, spread, day high/low, STALE/SUSPECT badges; double-click opens the order window |
| One-click strip | Off by default. Enabling it asks for confirmation; then SELL/BUY and the position ✕ act immediately. Turned off on reload and sign-out |
| Chart | M1–MN; candles, bars, line; MA 20, RSI 14, MACD; position, SL/TP and pending-order lines |
| Order window (F9) | Market and pending tabs, volume stepper, SL/TP with pip distance, server margin estimate, max deviation |
| Toolbox | Trade (positions + account summary), Pending Orders, History (deals, orders, balance; period and symbol filters; realized result), Journal |

**Dragging lines:** drag an SL, TP or pending line to move it. Drag a position's entry line to the profit side to
create a TP, or the loss side to create an SL. Release applies it. Esc, or releasing back at the starting point,
cancels. Grab the line itself: when labels
overlap, the chart shifts a label away from its line.

Closing without one-click needs a second click on the ✕ within 5 seconds. Double-click a position to change SL/TP or
close part of it.

## Data flow

* **Prices:** WebSocket `/ws/quotes`, authenticated per account for group pricing. It reconnects with backoff; while
  disconnected every symbol shows STALE and trading is disabled.
* **Account data:** polled every second (state, positions, pending orders, deals). Server-side executions such as SL,
  TP or stop-out appear in the Journal when their deal shows up.
* **Trades:** every click carries a new `client_request_id`. If the outcome is unknown (network failure, or 502/503/504
  from a proxy) it is retried once with the **same** id; if that fails too, the Journal says **OUTCOME UNKNOWN** and
  asks you to check positions before sending again.
* **One-click never changes your size:** an invalid lot value disables SELL/BUY instead of being rounded or capped.
* **Ordering:** a slow account response is discarded if a newer one has already been applied.
* **Session:** tokens are in `sessionStorage`; concurrent 401s share one refresh. Signing out wins over a refresh
  that is still in flight. Duplicating a browser tab copies the session; the second tab to refresh logs both out.
* **Chart history:** `limit` counts bars of stored data, so weekends don't empty the chart (a request is bounded to
  about four years of M1 data).

## Verified in the browser (against the dev stack)

Sign-in, live quotes, chart and indicators, market order with SL/TP, dragging SL and creating a TP from the entry
line, pending order place and cancel, partial and full close, one-click buy, history, journal, cent account switch, a
rejected order, backend outage and automatic reconnect, sign-out reset, desktop and phone-size layouts.

Not exercised in the browser: dragging a pending-order line, modifying a pending order, registering a new user, a
margin call or stop-out as seen by the terminal, and token expiry.

## Known limits

* No server push for executions yet (polling).
* Chart history is priced with the default display group, even for an account in another group.
* Dragging is mouse-only (no touch).
* npm skips esbuild's install script under the default settings here; Vite works without it.
