#!/bin/sh
# Dump the KT5 database to backups/ on the host.   ./infra/scripts/backup.sh [folder]
set -eu
cd "$(dirname "$0")/../.."
out="${1:-backups}"
umask 077   # the dump holds personal data and password hashes
mkdir -p "$out"
file="$out/kt5-$(date -u +%Y%m%dT%H%M%SZ).dump"
compose() { docker compose --env-file infra/.env.prod -f infra/docker-compose.yml "$@"; }

# written under a temporary name: a failed dump must never look like a backup
trap 'rm -f "$file.partial"' EXIT
compose exec -T postgres pg_dump -U kt5 -d kt5 --format=custom > "$file.partial"
compose exec -T postgres pg_restore --list < "$file.partial" > /dev/null
mv "$file.partial" "$file"
echo "$file"
