#!/bin/sh
# Restore a dump into a NEW database and check its books.  Never touches the live one.
#   ./infra/scripts/restore.sh backups/kt5-....dump [database name]
set -eu
[ $# -ge 1 ] || { echo "usage: $0 <dump file> [new database name]" >&2; exit 64; }
file="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
db="${2:-kt5_check}"
case "$db" in
  kt5|postgres|template*) echo "refusing to restore over '$db'" >&2; exit 64 ;;
  *[!a-z0-9_]*) echo "database name: lower-case letters, digits and _ only" >&2; exit 64 ;;
esac
cd "$(dirname "$0")/../.."
compose() { docker compose --env-file infra/.env.prod -f infra/docker-compose.yml "$@"; }

compose exec -T postgres createdb -U kt5 "$db"   # fails if it exists: nothing is overwritten
# --no-privileges: on a new server the restricted role doesn't exist yet. `provision` creates it and
# grants its rights on the next `up`.
compose exec -T postgres pg_restore -U kt5 -d "$db" --exit-on-error --no-privileges < "$file"
drift="$(compose exec -T postgres psql -U kt5 -d "$db" -Atc 'SELECT count(*) FROM v_account_balance_drift')"
compose exec -T postgres psql -U kt5 -d "$db" -Atc \
  "SELECT 'accounts ' || (SELECT count(*) FROM trading_accounts) || ', journal entries ' || (SELECT count(*) FROM journal_entries) || ', deals ' || (SELECT count(*) FROM deals)"
echo "accounts disagreeing with the ledger: $drift"
echo "restored into '$db' (drop it when done: dropdb -U kt5 $db, inside the postgres service)"
[ "$drift" = "0" ]
