# Deployment rehearsal

The first run of the containers, on a throw-away staging server, before any real client or money.
[Deployment](deployment.md) and [operations](operations.md) are what is being tested: where this plan and those
disagree with what you see, write it down and fix the document or the code.

**None of the Docker commands here has been run yet.** Expect some of them to need fixing; that is the point.

## Goal and pass criteria

The rehearsal passes when every box in the [results sheet](#results-sheet) is ticked, with no manual database edits
and no step that needed knowledge missing from the documents.

| Stage | What it proves | Rough time (estimate) |
|---|---|---|
| 0–2 | the server, files, certificates and settings | 1 h |
| 3–4 | images build; the tests pass on **Python 3.12** and a **real Redis** | 1 h |
| 5–7 | the stack starts, is locked down, and trades | 1–2 h |
| 8 | it survives failures | 1 h |
| 9–10 | backup, disaster recovery, upgrade and rollback | 1–2 h |
| 11 | real MT5 prices (can be a later day; needs market hours) | 1 day |

## 0. Server

A fresh Linux VM with nothing else on it (for example Ubuntu 24.04, 2–4 vCPU, 8 GB RAM, 40 GB disk), with Docker Engine
and the Compose plugin. Restrict ports 22, 80, 443 and 7400 to your own addresses.

```sh
docker version && docker compose version      # both answer
timedatectl | grep -i synchronized            # yes: ticks older than 5 s are rejected
sudo ss -ltn | grep -E ':(80|443|7400) '      # nothing yet
```

Don't copy any production secret or real client data to this machine.

## 1. Copy the project

The project isn't a git repository (putting it in one first makes releases and rollback much easier). To copy it as
it is, run this on the Windows machine, in the folder that **contains** `KT5`:

```powershell
tar -czf kt5.tar.gz --exclude=.venv --exclude=node_modules --exclude=__pycache__ --exclude=dist --exclude=.pytest_cache --exclude=.ruff_cache --exclude=.env --exclude=.env.prod --exclude=dev_seed.json KT5
```

Copy `kt5.tar.gz` to the server, then:

```sh
tar -xzf kt5.tar.gz && cd KT5          # run everything below from this folder
```

## 2. Certificates and settings

Self-signed certificates are enough for staging (the browser will warn once). Set `HOST` to the name you will type
in the browser. For a bare IP address, use `IP:<address>` instead of `DNS:$HOST` in both commands.

```sh
export HOST=staging.example.test       # point it at the server in DNS or your hosts file
mkdir -p "$HOME/kt5-certs/web" "$HOME/kt5-certs/gateway"
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=$HOST" -addext "subjectAltName=DNS:$HOST" \
  -keyout "$HOME/kt5-certs/web/privkey.pem" -out "$HOME/kt5-certs/web/fullchain.pem"
openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=$HOST" -addext "subjectAltName=DNS:gateway,DNS:$HOST" \
  -keyout "$HOME/kt5-certs/gateway/gateway.key" -out "$HOME/kt5-certs/gateway/gateway.crt"
chmod 755 "$HOME/kt5-certs/gateway" && chmod 644 "$HOME/kt5-certs/gateway/gateway.crt"
sudo chown 10001 "$HOME/kt5-certs/gateway/gateway.key" && sudo chmod 400 "$HOME/kt5-certs/gateway/gateway.key"
```

```sh
cp infra/.env.prod.example infra/.env.prod && chmod 600 infra/.env.prod
set_var() { sed -i "s|^$1=.*|$1=$2|" infra/.env.prod; }
for k in KT5_JWT_SECRET KT5_DB_OWNER_PASSWORD KT5_APP_DB_PASSWORD KT5_REDIS_PASSWORD; do
  set_var $k "$(openssl rand -hex 32)"; done
set_var KT5_DOMAIN "$HOST"
set_var KT5_WEB_CERT_DIR "$HOME/kt5-certs/web"
set_var KT5_GATEWAY_CERT_DIR "$HOME/kt5-certs/gateway"
echo "KT5_VERSION=r1" >> infra/.env.prod
grep -cE '^KT5_[A-Z_]+=$' infra/.env.prod        # must print 0: nothing left empty
alias kt5='docker compose --env-file infra/.env.prod -f infra/docker-compose.yml'
```

## 3. Build

```sh
kt5 config --quiet && echo "compose file ok"
kt5 build
docker images | grep -E 'kt5-(backend|web)'      # both tagged r1
```

Likely trouble: a version in `backend/requirements.lock` without a Python 3.12 Linux package (the versions were taken
from Windows and 3.14), `npm ci` rejecting the lock file, or a path in a Dockerfile.

## 4. Tests on Python 3.12 and a real Redis

Throw-away containers, separate from the stack:

```sh
docker network create kt5-test
docker run -d --name kt5-test-pg --network kt5-test -e POSTGRES_USER=kt5 -e POSTGRES_PASSWORD=kt5 -e POSTGRES_DB=kt5 postgres:16-alpine
docker run -d --name kt5-test-redis --network kt5-test redis:7.4-alpine
sleep 15
docker run --rm --network kt5-test -v "$PWD":/src:ro \
  -e KT5_TEST_DATABASE_URL=postgresql://kt5:kt5@kt5-test-pg:5432/kt5 \
  -e KT5_E2E_REDIS_URL=redis://kt5-test-redis:6379/0 \
  python:3.12-slim sh -ec '
    cp -r /src /tmp/kt5 && cd /tmp/kt5/backend
    pip install -q -c requirements.lock -e ".[dev]"
    KT5_DATABASE_URL=postgresql+asyncpg://kt5:kt5@kt5-test-pg:5432/kt5 alembic upgrade head
    python -m pytest -q -rs'
docker run --rm -v "$PWD/frontend":/src:ro node:22-alpine sh -ec 'cp -r /src /tmp/f && cd /tmp/f && npm ci --no-audit --no-fund && npm test'
docker rm -f kt5-test-pg kt5-test-redis && docker network rm kt5-test
```

Pass: no failures. The two backup-script tests are expected to be skipped (no PostgreSQL client in that image; stage 9
runs the real scripts). Read the other skip reasons printed by `-rs`: there should be none.

## 5. Start the stack

```sh
kt5 up -d
sleep 60
kt5 ps -a
```

Pass: `migrate` and `provision` are `Exited (0)`; `postgres`, `redis`, `api`, `gateway`, `trigger`, `risk`,
`maintenance`, `web` are `healthy`. Otherwise `kt5 logs <service>`.

```sh
kt5 run --rm api python -m app.cli create-admin admin@staging.example.test
kt5 run --rm gateway python -m app.gateway.cli create-source rehearsal-sim      # copy the key
export SIM_KEY=<the key>
kt5 run -d --name kt5-sim -v "$PWD/backend/scripts:/sim:ro" gateway \
  python /sim/bridge_sim.py --host gateway --tls --cafile /run/kt5/certs/gateway.crt --source rehearsal-sim --key "$SIM_KEY"
curl -sk https://localhost/health                                                # "quotes_live": true
docker logs --tail 5 kt5-sim
```

The simulator invents prices and **doesn't reconnect**: after anything that restarts the gateway, run
`docker rm -f kt5-sim` and start it again. Define a shortcut:

```sh
sim() { docker rm -f kt5-sim >/dev/null 2>&1; kt5 run -d --name kt5-sim -v "$PWD/backend/scripts:/sim:ro" gateway python /sim/bridge_sim.py --host gateway --tls --cafile /run/kt5/certs/gateway.crt --source rehearsal-sim --key "$SIM_KEY"; }
```

## 6. Locked down

| Check | Command | Pass |
|---|---|---|
| HTTP redirects | `curl -sI http://localhost/` | `301` to `https://` |
| Security headers on page, asset and API | `curl -skI https://localhost/` (repeat for an `/assets/…` file and `/health`) | `Strict-Transport-Security` and `Content-Security-Policy` on each |
| API documentation not exposed | `curl -sk https://localhost/openapi.json \| head -c 100` | the web page's HTML, not JSON |
| Internal ports closed | from another machine, try 5432, 6379, 8000 | refused or filtered |
| Restricted database role | `kt5 exec postgres psql -h 127.0.0.1 -U kt5_app -d kt5 -c 'DELETE FROM deals'` | `permission denied` |
| Gateway refuses plain TCP | the simulator command without `--tls --cafile …` | no welcome; `kt5 logs gateway` shows no connection |
| Services not root | `kt5 exec api id` | uid 10001 |

Forged client address: from **another machine**, sign in with a made-up header, then read what was recorded.

```sh
curl -sk https://<HOST>/api/v1/auth/login -H 'X-Forwarded-For: 203.0.113.9' -H 'Content-Type: application/json' \
  -d '{"email":"admin@staging.example.test","password":"<password>"}' -o /dev/null -w '%{http_code}\n'
kt5 exec postgres psql -U kt5 -d kt5 -Atc "SELECT action, ip_address FROM audit_log ORDER BY id DESC LIMIT 1"
```

Pass: `auth.login` with that machine's address, **not** `203.0.113.9` and not a `172.…` Docker address.

## 7. Trading in the browser

Open `https://<HOST>` with the developer console open.

| # | Do | Pass |
|---|---|---|
| 7.1 | register a client; open a Standard and a Cent account | both listed |
| 7.2 | as admin (Back office): deposit 10,000 USD and 100 USD | balances 10,000.00 USD and 10,000.00 USC |
| 7.3 | watch Market Watch and the chart for a minute | prices move; chart updates; no console or CSP errors |
| 7.4 | Cent: open the order window, 1.00 lot EURUSD at 1:100 | margin about 1,085 USC |
| 7.5 | Standard: 0.01 lot EURUSD | margin about 10.85 USD |
| 7.6 | buy; set SL and TP close to the price; wait | closes by itself, History shows TP or SL |
| 7.7 | place a pending order near the price; wait | fills by itself |
| 7.8 | partial close; hedge (buy and sell) | two independent tickets; the right one shrinks |
| 7.9 | Standard: buy 8 lots, then set EURUSD spread markup to 2000 points in Back office (set it back afterwards) | stop-out; Back office → Overview → risk events shows `STOP_OUT` and `LIQUIDATION` |
| 7.10 | Back office → Overview, Price feed, Audit | ledger balanced; source `HEALTHY`; your actions listed |

## 8. Failure drills

Keep one position with SL and TP open throughout. After each drill, `kt5 ps -a` must return to all healthy.

| # | Do | Pass |
|---|---|---|
| 8.1 | `docker rm -f kt5-sim` | prices `STALE` within seconds; a market order is refused; nothing closes. `sim` recovers |
| 8.2 | with the simulator connected: `time kt5 stop gateway` | well under 10 s; log shows `SIGTERM received`. Then `kt5 start gateway; sim` |
| 8.3 | `time kt5 stop` then `kt5 up -d; sim` | each service stops promptly (no 10 s kill) |
| 8.4 | `kt5 kill -s STOP trigger`, wait a minute, `kt5 ps`; then `kt5 kill -s CONT trigger` | shows unhealthy, then recovers |
| 8.5 | the same for `risk` | the same |
| 8.6 | `kt5 restart redis` | prices go stale, come back without restarting anything else; nothing executes meanwhile |
| 8.7 | `kt5 restart postgres` | requests fail briefly; all services recover; ledger still balanced |
| 8.8 | `kt5 restart api` while the terminal is open | terminal reconnects and stays signed in |
| 8.9 | `sudo reboot` | everything returns by itself (then `sim`) |
| 8.10 | `kt5 run --rm maintenance python -m app.maintenance --once; echo $?` | `books OK`, exit 0 |

## 9. Backup and disaster recovery

```sh
sh infra/scripts/backup.sh
sh infra/scripts/restore.sh backups/<file> kt5_check          # reports 0 accounts disagreeing
kt5 exec postgres dropdb -U kt5 kt5_check
```

Then rehearse losing the server. **This erases the staging database**; first check you are on staging and copy the
backup off the machine.

```sh
kt5 down -v
```

Follow [disaster recovery](operations.md#disaster-recovery) from "On a new server", exactly as written.
Pass: sign in with the old passwords; balances, positions and history match what you noted before the backup; the
restricted-role check from stage 6 still says `permission denied`. Record how long it took.

## 10. Upgrade and rollback

Make a visible, harmless change (for example the page title in `frontend/index.html`), then follow
[Upgrading](deployment.md#upgrading) with `KT5_VERSION=r2`.
Pass: the change appears and data is intact. Then roll back to `r1` as written there: the old title returns.
Record the outage length.

## 11. Real prices (MT5)

On a Windows machine with a **demo** MT5 account, signed in with its investor (read-only) password:

1. Copy `gateway.crt` there and install it as a trusted root certificate (or use a publicly trusted certificate).
   The name in `InpGatewayHost` must match the certificate.
2. Stop the simulator, create a second source, and follow [bridge/README.md](../bridge/README.md) with TLS on.

| Check | Pass |
|---|---|
| connect | source `HEALTHY`; all eight symbols fresh (broker suffixes such as `.m` need the feed symbol name set in Back office); review any symbol-specification mismatch events |
| lot size | with nothing open, Back office → Symbols shows the same contract size as MT5's symbol specification; a different size while a position is open waits until it is closed |
| compare | bid/ask in KT5 equal MT5's plus the configured markup |
| unplug the network for 2 minutes | prices go stale, orders refused; reconnects by itself without duplicate or old ticks |
| restart `gateway`, then the MT5 terminal | reconnects by itself |
| market close and reopen (a weekend) | nothing executes while closed; the opening gap is handled; swaps charged once per day |
| 24 hours running | no crashes; note disk growth and memory (`docker stats`) |

KT5 must never place an order on this account: confirm its history is empty at the end.

## Results sheet

Copy this table, and note the date, the version and who ran it.

| Stage | Pass | Notes, deviations, timings |
|---|---|---|
| 0 Server | ☐ | |
| 1–2 Files, certificates, settings | ☐ | |
| 3 Build | ☐ | |
| 4 Tests on 3.12 + Redis | ☐ | |
| 5 Start | ☐ | |
| 6 Locked down | ☐ | |
| 7 Trading | ☐ | |
| 8 Failure drills | ☐ | |
| 9 Backup and recovery | ☐ | time to recover: |
| 10 Upgrade and rollback | ☐ | outage: |
| 11 MT5 | ☐ | |

When something fails, keep `kt5 ps -a`, `kt5 logs --since 30m > rehearsal.log` and the command you ran. Check the log
for secrets before sharing it.

## Afterwards

`kt5 down -v`, then delete the VM, its certificates and the copied files.

Not covered here, and still needed before real clients: load testing, monitoring and alerting, off-host backups, a
security review, and legal and regulatory advice. See [Before real clients](deployment.md#before-real-clients).
