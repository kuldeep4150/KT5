# Deploying KT5 (Phase J)

One Linux host running Docker Compose, plus a Windows machine running MetaTrader 5 as the price source.

> **Not yet exercised:** the container images, the Compose file and the Nginx configuration have not been built or run
> (no Docker or Nginx on the development machine). The processes they start are covered by
> `backend/tests/test_e2e_stack.py`. Do a full rehearsal on a staging host before taking real money. See
> [Before real clients](#before-real-clients).

## What runs

| Service | Role | Instances | Published |
|---|---|---|---|
| `web` | Nginx: TLS, web terminal, proxy for `/api` and `/ws` | 1 | 80, 443 |
| `api` | REST and WebSocket | 1 | no |
| `gateway` | receives prices from the MT5 bridge (its own TLS) | **1** | 7400 |
| `trigger` | SL/TP, pending orders, expiry | **1** | no |
| `risk` | margin call, stop-out, swaps | **1** | no |
| `maintenance` | ledger check, token and tick clean-up | **1** | no |
| `postgres`, `redis` | data; latest quotes and rate limits | 1 | no |
| `migrate`, `provision` | one-shot: schema, then the restricted database role | per `up` | no |

Services connect to PostgreSQL as `kt5_app`, which can't change the schema, disable triggers, truncate, or rewrite the
ledger. Only `migrate`, `provision` and backups use the owner, `kt5`.

## 1. Prepare the host

* Docker Engine with the Compose plugin; the clock synchronised (NTP). Ticks older than 5 s are rejected.
* Firewall: 80 and 443 for clients; **7400 only from the bridge machine's address**. Docker's published ports bypass
  `ufw`: restrict them in the cloud firewall or the `DOCKER-USER` chain, or bind to a private interface with
  `KT5_GATEWAY_PUBLISH=10.0.0.2:7400`.
* Disk: raw ticks are the bulk of it. Budget roughly 0.5 GB per day for eight busy symbols (an estimate, not measured)
  times `KT5_TICK_RETENTION_DAYS` (default 90), plus backups.

## 2. Certificates

Two directories on the host:

| Directory | Files | Used by |
|---|---|---|
| `KT5_WEB_CERT_DIR` | `fullchain.pem`, `privkey.pem` | `web` |
| `KT5_GATEWAY_CERT_DIR` | `gateway.crt`, `gateway.key` | `gateway` |

The gateway runs as uid 10001 and must be able to read its key:

```sh
sudo chown 10001 gateway.key && sudo chmod 400 gateway.key
```

MT5 verifies the gateway's certificate with the Windows certificate store, and the name must match `InpGatewayHost`.
Use a publicly trusted certificate. A private CA also has to be installed on the Windows machine.

## 3. Configure and start

```sh
cp infra/.env.prod.example infra/.env.prod
chmod 600 infra/.env.prod
# fill in every empty value; generate secrets with: openssl rand -hex 32
# and set KT5_VERSION to the release's tag, so a later upgrade can go back to it
docker compose --env-file infra/.env.prod -f infra/docker-compose.yml up -d --build
docker compose --env-file infra/.env.prod -f infra/docker-compose.yml ps -a
```

The commands below use this shorthand:

```sh
alias kt5='docker compose --env-file infra/.env.prod -f infra/docker-compose.yml'
```

In `ps -a`, `migrate` and `provision` should show `Exited (0)`; everything else `healthy` (the gateway is healthy before any
bridge connects).

## 4. First administrator and price source

```sh
kt5 run --rm api python -m app.cli create-admin you@your-domain      # prompts for a password
kt5 run --rm gateway python -m app.gateway.cli create-source mt5-feed-1 --cidr <bridge ip>/32
```

The second command prints the API key **once**. Check that the gateway sees the bridge's real address (the log line
`bridge ... connected from <ip>`) before relying on `--cidr`; if it shows a Docker address, remove the restriction and
use the firewall.

## 5. Connect MetaTrader 5

Follow [bridge/README.md](../bridge/README.md) with `InpGatewayHost` = the certificate's name, `InpUseTLS = true`,
`InpSourceName` and `InpApiKey` from step 4. KT5 only reads prices from this terminal; use an account with no trading
rights (an investor password) so that stays true.

## 6. Check before opening to clients

1. `https://<domain>/health` shows `"quotes_live": true`.
2. Back office → **Price feed**: the source is `HEALTHY` and all symbols have fresh quotes.
3. Back office → **Overview**: ledger check is balanced.
4. Set trading sessions, spreads, commission, leverage and exposure limits. With **no sessions configured a symbol is
   always open**; only quote staleness stops trading at weekends.
5. With a test account: deposit, buy, set SL/TP, close, then reverse the deposit.
6. Take a backup and restore it somewhere else ([operations](operations.md#backups)).

## Upgrading

Do it outside market hours: trading is down from step 3 until the new services are healthy, and SL/TP and stop-outs
don't run meanwhile.

1. Take a backup: `sh infra/scripts/backup.sh`.
2. Get the new release, set `KT5_VERSION=<new tag>` in `infra/.env.prod` (keeping the old image for rollback) and
   build while the old services still run: `kt5 build`.
3. Stop everything that uses the database, so old code never runs against the new schema:
   `kt5 stop web api gateway trigger risk maintenance`
4. `kt5 up -d`, then `kt5 ps -a`. If `migrate` failed, read `kt5 logs migrate`; nothing was changed by a failed
   migration, so set the old `KT5_VERSION` back and `kt5 up -d --no-build`.

Migration `0005` (cent lot size) stops with an error while cent accounts hold open positions or pending orders. Check
**before step 3**, and close them first (both numbers must be 0):

```sh
kt5 exec postgres psql -U kt5 -d kt5 -Atc "SELECT (SELECT count(*) FROM positions p JOIN trading_accounts a ON a.login = p.account_login WHERE p.status = 'OPEN' AND a.currency = 'USC'), (SELECT count(*) FROM orders o JOIN trading_accounts a ON a.login = o.account_login WHERE o.state = 'PLACED' AND a.currency = 'USC')"
```

**Rollback:** if the release added no migration, set the old `KT5_VERSION` and run `kt5 up -d --no-build`. If it did,
the old image can't start against the newer schema: restore the pre-upgrade backup
([disaster recovery](operations.md#disaster-recovery)). That loses every trade since, so prefer fixing forward. Don't
run `alembic downgrade` on live data.

## Before real clients

* Run the [deployment rehearsal](rehearsal.md) on a staging host; none of the container setup has been run yet.
* Attach the EA to a live chart and watch it through a disconnect, a market close and a reopen.
* Load-test with the expected number of terminals. The API is a single process; running more needs a load balancer
  with WebSocket support and a check of PostgreSQL's connection limit (each process may open 30).
* Test against the real Redis used in production (automated tests use an in-process substitute).
* Add monitoring and alerting ([operations](operations.md#monitoring)); nothing here pages anyone.
* Not provided: off-host backup copies, high availability, email, two-factor sign-in, two-person approval for money
  operations, KYC document handling.
* Running a B-book brokerage is regulated. Get legal and regulatory advice for your jurisdiction.
