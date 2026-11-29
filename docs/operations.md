# KT5 runbooks

`kt5` stands for `docker compose --env-file infra/.env.prod -f infra/docker-compose.yml`, run from the project folder.

## Monitoring

Docker marks a service unhealthy but **does not restart it** for that (it restarts only processes that exit). Alert on:

| Signal | How to see it | Meaning |
|---|---|---|
| any service not `healthy` | `kt5 ps -a` | `trigger` unhealthy: SL/TP and pending orders aren't firing. `risk`: no stop-outs, or at least one account can't be processed |
| `failed for account` | `kt5 logs risk` | that account gets no margin call, stop-out or swap until fixed; others are unaffected |
| `LEDGER CHECK FAILED` | `kt5 logs maintenance` | balances disagree with the ledger: see below |
| `/health` `quotes_live: false` | HTTPS request | the API lost Redis; all prices are stale |
| bridge not `HEALTHY` | Back office → Price feed | no prices; orders are refused |
| `STOP-OUT`, `MARGIN CALL` | `kt5 logs risk` | client risk events |
| `tick persistence queue full` | `kt5 logs gateway` | database too slow; tick history is being lost |
| disk above 80 % | host | PostgreSQL stops accepting writes when full |

## Backups

```sh
sh infra/scripts/backup.sh                    # writes backups/kt5-<UTC time>.dump
sh infra/scripts/restore.sh backups/<file> kt5_check     # restore into a scratch database and verify it
```

Schedule the backup (for example hourly from cron), copy the files off the host, encrypt them (they hold personal data
and password hashes), and run the restore check regularly. A dump is a point in time: trades after it are lost. For
less loss than that, set up PostgreSQL continuous archiving (not included).

### Disaster recovery

On a **new server**: do sections 1–3 of [deployment](deployment.md) except the final `up`, using the same
`KT5_VERSION` as the backup, then `kt5 build` and `kt5 up -d postgres`. Copy the backup file over and continue below.

1. `kt5 stop api gateway trigger risk maintenance web`
2. `sh infra/scripts/restore.sh backups/<file> kt5_restored`. It must report 0 drifted accounts.
3. Swap the databases (keeps the damaged one for investigation):
   ```sh
   kt5 exec postgres psql -U kt5 -d postgres -c 'ALTER DATABASE kt5 RENAME TO kt5_damaged' -c 'ALTER DATABASE kt5_restored RENAME TO kt5'
   ```
4. `kt5 up -d`. This applies any newer migrations and creates the restricted role's grants, which the restore
   deliberately leaves out.
5. Reconcile: list what happened after the backup from `kt5_damaged` (deals, journal entries), and correct accounts
   with admin adjustments that say why.

## No prices

1. Back office → Price feed: source status and latest feed events.
2. MT5 machine: terminal logged in? EA attached, "Algo Trading" on? The Experts tab shows connect and TLS errors.
3. `kt5 logs --since 10m gateway`: refused key, certificate error, rejected ticks, spike holds.
4. Clock skew on either machine rejects ticks (older than 5 s or more than 1 s in the future).
5. While prices are stale, market orders are refused and SL/TP and stop-out wait. That is deliberate: never enter
   prices by hand. After a long outage, check accounts at risk before the market reopens.

A symbol stuck `SUSPECT` after a real gap clears once the new level repeats; see
[bridge-protocol.md](bridge-protocol.md).

## A worker is unhealthy or stopped

```sh
kt5 logs --since 15m trigger      # or risk, gateway, maintenance
kt5 restart trigger
```

Restarting is safe: every action is re-checked under a database lock. Afterwards, review positions whose SL/TP price
was crossed during the outage: they close at the price **when the worker returns**, if still crossed. Never run two
stacks against one database on purpose.

## Ledger check failed

Treat as an incident. `kt5 stop api trigger risk`, take a backup, then find the accounts:

```sh
kt5 exec postgres psql -U kt5 -d kt5 -c 'SELECT * FROM v_account_balance_drift'
```

The triggers prevent this in normal operation, so look for manual SQL, a partial restore or disk corruption. Don't edit
balances; correct through journal entries once the cause is known.

## Secrets

| Secret | To change |
|---|---|
| Bridge API key | `kt5 run --rm gateway python -m app.gateway.cli rotate-key mt5-feed-1`, paste into the EA, then `kt5 restart gateway` to end the old session |
| `KT5_JWT_SECRET` | edit `.env.prod`, `kt5 up -d`. Access tokens stop working; terminals refresh and carry on |
| `KT5_APP_DB_PASSWORD`, `KT5_REDIS_PASSWORD` | edit, `kt5 up -d` |
| `KT5_DB_OWNER_PASSWORD` | first `kt5 exec postgres psql -U kt5 -c '\password kt5'`, then edit and `kt5 up -d` (the variable only sets the password when the volume is first created) |
| Certificates | replace the files, `kt5 restart web` or `kt5 restart gateway` |

**A compromised account:** Back office → Clients → Users → set `SUSPENDED`. They are signed out and pending orders are
rejected when triggered; SL/TP and stop-out still protect open positions.

**Suspected theft of sign-in tokens for everyone:** change `KT5_JWT_SECRET`, and revoke refresh tokens:

```sh
kt5 exec postgres psql -U kt5 -d kt5 -c 'UPDATE refresh_tokens SET revoked_at = now() WHERE revoked_at IS NULL'
```

## Stopping trading

* One symbol: Back office → Symbols → trade mode `CLOSE_ONLY` or `DISABLED`.
* One account: disable trading on the account.
* Everything, in an emergency: `kt5 stop gateway`. Prices go stale within seconds and nothing executes, including
  SL/TP and stop-outs.

## Housekeeping

`maintenance` runs hourly. A single pass by hand (exit code 2 = ledger check failed):

```sh
kt5 run --rm maintenance python -m app.maintenance --once
```

Deleting old ticks frees space for reuse but doesn't shrink files. The `ticks` table is not partitioned.
