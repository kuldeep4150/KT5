# KT5 Web Trading Platform

An independent web trading platform with an internal B-book execution engine, hedging positions,
an immutable double-entry ledger and an MT5-style web terminal. The design is in
[docs/architecture.md](docs/architecture.md).

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| A | Architecture, PostgreSQL schema, Alembic migrations | ✅ |
| B | `KT5_PRICE_BRIDGE.mq5` + market gateway | ✅ |
| C | Latest-quote cache + WebSocket price distribution | ✅ |
| D | Auth (JWT + refresh), CRM, Standard/Cent accounts | ✅ |
| E | Decimal finance library, margin, ledger service | ✅ |
| F | B-book engine: market/pending orders, hedging, SL/TP | ✅ |
| G | Risk engine: margin call, stop-out, exposure limits | ✅ |
| H | React web terminal | ✅ |
| I | Admin back-office | ✅ |
| J | Test suite, Docker Compose, runbooks | ✅ (containers not yet built or run) |

## Local setup

```powershell
docker compose -f infra/docker-compose.dev.yml up -d
cd backend
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
alembic upgrade head
pytest                                   # static schema tests
$env:KT5_TEST_DATABASE_URL = "postgresql://kt5:kt5@localhost:5432/kt5"; pytest -m db   # DB invariant tests
```

To preview migration SQL without a database, run `alembic upgrade head --sql`.

## Price feed (Phase B)

```powershell
cd backend
python -m app.gateway.cli create-source mt5-feed-1     # prints the API key once
python -m app.gateway                                  # gateway on :7400
python scripts/bridge_sim.py --key <api key>           # simulated feed, no MT5 needed
```

For a real feed, install `bridge/KT5_PRICE_BRIDGE.mq5` in MT5 (see [bridge/README.md](bridge/README.md)).
Quotes appear in Redis at `kt5:quote:{SYMBOL}` and on the `kt5:ticks` channel ([protocol](docs/bridge-protocol.md)).

## Market data API (Phase C)

```powershell
cd backend
uvicorn app.main:app --port 8000 --ws-max-size 65536   # WebSocket ws://localhost:8000/ws/quotes, REST /api/v1/market/*
```

Prices are per-group with spread markup applied, conflated to at most 10 updates/s per symbol. Spec:
[docs/market-data-api.md](docs/market-data-api.md).

## Auth & accounts (Phase D)

```powershell
cd backend
python -m app.cli create-admin you@example.com   # first SUPERADMIN (password prompted)
```

JWT access + rotating refresh tokens, Standard (USD) and Cent (USC) accounts, and admin CRM with an audit trail.
Spec: [docs/auth-accounts.md](docs/auth-accounts.md).

## Finance & ledger (Phase E)

Decimal-only margin, P&L and FX conversion, plus a ledger service that is the only way money moves: locked,
balanced and idempotent. Spec: [docs/ledger-finance.md](docs/ledger-finance.md).

## Trading engine (Phase F)

```powershell
cd backend
python -m app.engine.worker        # SL/TP + pending-order trigger worker (run one instance)
```

Market and pending orders, hedged positions, partial closes, and SL/TP. Fills use only live group-priced quotes and
book through the ledger in the same transaction. Spec: [docs/trading-engine.md](docs/trading-engine.md).

## Risk engine (Phase G)

```powershell
cd backend
python -m app.risk.worker          # margin call, stop-out, swaps, margin re-pricing (run one instance)
```

Margin calls, worst-first stop-out with credit forfeiture and negative balance protection, exposure limits including
the house's net exposure, trading sessions, and idempotent overnight swaps. Spec: [docs/risk-engine.md](docs/risk-engine.md).

## Web terminal (Phase H)

```powershell
backend\.venv\Scripts\python.exe backend\scripts\dev_stack.py
```

```powershell
npm --prefix frontend run dev
```

Open http://127.0.0.1:5173 and sign in with the demo login in `backend/scripts/dev_seed.json` (created with
random passwords the first time the dev stack runs).
Setup, behaviour and known limits: [docs/web-terminal.md](docs/web-terminal.md).

## Back office (Phase I)

Staff press **Back office** in the web app: client accounts and money, symbol and group settings, exposure limits,
price-feed health and the audit log. Rules: [docs/admin.md](docs/admin.md).

## Tests

```powershell
$env:KT5_TEST_DATABASE_URL = "postgresql://kt5:kt5@localhost:5432/kt5"
```

```powershell
powershell -File scripts/check.ps1
```

Lint, backend tests (including the database and end-to-end tests), and the frontend's types, tests and build.
Use a disposable database: tests write to it, and the end-to-end test creates and drops its own databases and a role.

## Deployment (Phase J)

Docker Compose stack with Nginx, TLS and a restricted database role: [docs/deployment.md](docs/deployment.md).
Monitoring, backups and incidents: [docs/operations.md](docs/operations.md).

Hosting on Render with a Supabase database: [docs/deploy-render.md](docs/deploy-render.md).

