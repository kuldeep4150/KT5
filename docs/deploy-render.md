# Going live on GitHub, Render and Supabase

Plan for hosting KT5 on [Render](https://render.com) with a [Supabase](https://supabase.com) database, and connecting
MT5 to it. This is an alternative to the single-server [deployment](deployment.md).

> **Status:** the code is ready and the setup was rehearsed on a development PC with a local database standing in for
> Supabase. Nothing has run on Render or Supabase, and the image hasn't been built. Prices and limits were read on
> 2026-11-29 and change; check them before buying.

## Start with demo money

Run the first live version with demo funds only. Taking client money for a B-book is a regulated activity in most
countries, and your broker's terms may forbid redistributing its MT5 prices. Check both before real clients.

## Architecture

```
 Windows PC / VPS                          Render (one region)                    Supabase (same region)
 ┌───────────────────────┐                ┌───────────────────────────┐          ┌──────────────┐
 │ MT5 + KT5_PRICE_BRIDGE│                │ web:     API + terminal   │──────────│ PostgreSQL   │
 │        │ 127.0.0.1    │                │ worker:  trigger          │──────────│ (session     │
 │        ▼              │   TLS (out)    │ worker:  risk             │──────────│  pooler)     │
 │ KT5 price gateway ────┼───────────────▶│ worker:  maintenance      │          └──────▲───────┘
 │        └──────────────┼────────────────┼─▶ Key Value (Redis)       │                 │
 └────────┬──────────────┘                └───────────────────────────┘                 │
          └──────────────────────────────── TLS (out) ──────────────────────────────────┘
```

**The price gateway can't run on Render.** The MT5 bridge speaks raw TCP, and Render's public services accept only
HTTP traffic. The gateway therefore runs next to MT5 and connects *out* to Render's Key Value store and to Supabase.
No inbound port is opened anywhere, and MT5 talks to it on `127.0.0.1`. That machine must run all the time: if it is
off, prices are stale and nothing trades.

## Monthly cost (approximate)

| Item | Plan | USD / month |
|---|---|---|
| Render web (API + terminal) | 1 CPU, 2 GB | 25 |
| Render workers: trigger, risk, maintenance | 0.5 CPU, 512 MB each | 21 |
| Render Key Value | 256 MB | 10 |
| Supabase | Pro (daily backups, no pausing) | 25 |
| Windows machine for MT5 | your own PC, or a VPS | not quoted |
| **Total without the Windows machine** | | **about 81** |

Free plans don't fit: free Render services sleep when idle and have no background workers; free Supabase projects
pause after a week of inactivity and have no automatic backups.

## 1. GitHub

The project is already a local Git repository with a first commit. Secrets are ignored (`.gitignore`): only
`*.example` settings files are committed.

1. On github.com create a repository named for example `kt5`: **Private**, with no README, licence or `.gitignore`.
2. Push, replacing `<your-account>`. Sign in yourself when Git asks.

```powershell
git remote add origin https://github.com/<your-account>/kt5.git
```

```powershell
git push -u origin main
```

## 2. Supabase

1. Create a project in a region Render also offers (Oregon, Ohio, Virginia, Frankfurt, Singapore). Choose a long
   database password and keep it to yourself.
2. **Turn the Data API off** (Project Settings → Data API). KT5 doesn't use it. Setup in step 3 also removes the
   public API roles' rights on every table, but do this first: tables are exposed between creating and securing them.
3. **Connect → Session pooler** gives the host, and the user `postgres.<project ref>`, port 5432. Don't use the
   direct connection (IPv6 by default) or the transaction pooler (port 6543).
4. In the database settings, raise the session pooler's **pool size to at least 30** if it is lower: the five KT5
   programs together use up to about 25 connections.
5. Download the database certificate (Database settings → SSL) for `KT5_DATABASE_CA_FILE`.

## 3. Set up the database (from your PC)

Needs Python 3.12 or newer and the backend's packages (this PC already has them in `backend\.venv`).

```powershell
Copy-Item infra\owner.env.example infra\owner.env
```

Fill in `infra\owner.env`: the pooler host, project ref, owner password, and a new password for the restricted role
(letters and digits). Then run:

```powershell
powershell -File scripts/run-gateway.ps1 -EnvFile infra\owner.env -Module alembic -Arguments "upgrade head"
```

```powershell
powershell -File scripts/run-gateway.ps1 -EnvFile infra\owner.env -Module app.db.provision
```

Run both again after any release that adds a migration, **before** deploying it, with the Render services suspended.

Check in Supabase's SQL editor that the public roles can read nothing (expected result: no rows):

```sql
SELECT r.rolname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
CROSS JOIN pg_roles r
WHERE n.nspname = 'public' AND c.relkind IN ('r','v') AND r.rolname IN ('anon','authenticated','service_role')
  AND has_table_privilege(r.oid, c.oid, 'SELECT, INSERT, UPDATE, DELETE');
```

## 4. Render

1. In [render.yaml](../render.yaml) set `region` (four services and the Key Value store) and the site address in
   `KT5_ALLOWED_ORIGINS`. Put the gateway machine's public IP in `ipAllowList`. Commit and push.
2. Render → New → Blueprint → the repository.
3. When asked for `KT5_DATABASE_URL` (four times), enter the **restricted** role:
   `postgresql+asyncpg://kt5_app.<project ref>:<password>@<pooler host>:5432/postgres?ssl=require`
4. Deploy. `kt5-web` should answer `https://<address>/health`. If its address differs from the one in
   `KT5_ALLOWED_ORIGINS`, correct the file, push and sync.
5. In the `kt5-web` Shell: `python -m app.cli create-admin you@your-domain`.
6. **Check the client address.** Sign in from your own network, then in Back office → Audit (or the SQL editor,
   `SELECT ip_address, action FROM audit_log ORDER BY id DESC LIMIT 5`) the address must be your public IP. If it is a
   Render address, raise `KT5_TRUSTED_PROXY_HOPS` by one and check again. Never set it higher than needed: a caller
   could then choose the recorded address. How many proxies Render uses isn't documented.

Deploys are manual (`autoDeployTrigger: off`): use **Manual Deploy** on each service after checking a release.

## 5. MT5 and the price gateway

On the Windows machine (it can be this PC for testing), in the project folder:

```powershell
Copy-Item infra\gateway.env.example infra\gateway.env
```

Fill it in: the restricted database URL, the Key Value **external** URL (`rediss://…`, from the Render dashboard), a
random `KT5_JWT_SECRET` (not the web service's), and the site address. Create the bridge key (shown once), then start
the gateway and leave it running:

```powershell
powershell -File scripts/run-gateway.ps1 -Module app.gateway.cli -Arguments "create-source mt5-feed-1 --cidr 127.0.0.1/32"
```

```powershell
powershell -File scripts/run-gateway.ps1
```

Then follow [bridge/README.md](../bridge/README.md): host `127.0.0.1`, port 7400, TLS off (the traffic never leaves
the machine). Use a demo account with its investor password, in a terminal with no other Expert Advisors.

For a machine that runs unattended, start the script from Task Scheduler at start-up (and MT5 too). That isn't set up
for you.

## 6. Before calling it live

Run stages 6–8 of the [rehearsal](rehearsal.md) against the Render address, plus:

* Back office → Price feed is `HEALTHY`; contract sizes match MT5.
* Measure the delay from an MT5 price to the browser, and the time an order takes.
* Switch off the gateway machine: prices go stale and orders are refused; everything recovers when it returns.
* Confirm the Supabase `anon` key can read nothing.
* Set up alerts: Render restarts a worker that exits, but nothing tells you that a running worker has stopped
  doing its job (the health checks used by the Compose setup don't run here).
