# KT5_PRICE_BRIDGE (MQL5 Expert Advisor)

Streams Bid/Ask quotes and symbol specs from one MT5 terminal to the KT5 Market Gateway.
**It is read-only.** It contains no trade functions and never sends, modifies or reads orders.
Wire format: [docs/bridge-protocol.md](../docs/bridge-protocol.md).

## Install

1. Create a bridge source in KT5. The key is printed once:
   ```powershell
   cd backend; .\.venv\Scripts\python -m app.gateway.cli create-source mt5-feed-1 --cidr <VM-IP>/32
   ```
2. Copy `KT5_PRICE_BRIDGE.mq5` to `<MT5 data folder>\MQL5\Experts\` (File → Open Data Folder) and compile it in
   MetaEditor (F7), or from the command line:
   ```powershell
   & "C:\Program Files\MetaTrader 5\MetaEditor64.exe" /compile:"KT5_PRICE_BRIDGE.mq5" /log:"compile.log"
   ```
3. In MT5: **Tools → Options → Expert Advisors → Allow WebRequest for listed URL** and add the gateway host.
   MQL5 sockets are refused for hosts not on this list.
4. Attach the EA to **one** chart of any symbol. Enable Algo Trading so the EA runs; the EA itself never trades.
5. Set the inputs:

| Input | Default | Notes |
|---|---|---|
| `InpGatewayHost` / `InpGatewayPort` | 127.0.0.1 / 7400 | |
| `InpUseTLS` | false | Use `true` across any untrusted network |
| `InpSourceName` / `InpApiKey` | | From step 1 |
| `InpSymbols` | 8 majors + XAUUSD | **Broker** names, e.g. `EURUSD.m`. Map them in KT5 via `instruments.source_symbol` |
| `InpRefreshMs` / `InpRefreshMaxQuietS` | 1000 / 30 | Quiet-symbol keep-alive (see protocol doc) |

The chart comment shows connection state, ticks sent, the current sequence number and the detected server UTC offset.

## Trying it against the local development stack

Run `python scripts/dev_stack.py --no-sim` (in `backend/`) so that the simulator doesn't mix invented prices with
real ones, create the source in the `kt5_dev` database
(`KT5_DATABASE_URL=postgresql+asyncpg://kt5:kt5@127.0.0.1:5433/kt5_dev`), and keep `InpUseTLS` false with host
`127.0.0.1`.

Use a **demo** account signed in with its investor (read-only) password, in a terminal that runs no other Expert
Advisors: switching on Algo Trading applies to every EA in that terminal.

## Requirements

* The VM clock must be **NTP-synced**. Tick times are converted from broker server time to UTC using `TimeGMT()`.
  If the logged `tz_offset` looks wrong (for example, not a whole number of hours for most brokers), check the clock.
* One EA instance per source name. A second connection with the same source replaces the first.

## How ticks are captured

`CopyTicks(COPY_TICKS_INFO)` runs per symbol every `InpTimerMs`, continuing from the last sent tick's millisecond timestamp.
Ticks that share that millisecond are counted, so none are skipped or sent twice. On reconnect, capture resumes
from the current quote: ticks that happened during the outage are not replayed, because they would be stale.
