#!/usr/bin/env bash
# Start / stop one database at a time.
#   ./db.sh up <db>       start and wait until healthy
#   ./db.sh down <db>     stop and DELETE its data (clean state for the next run)
#   ./db.sh stop <db>     stop but keep data (e.g. to reuse a seeded dataset)
#   ./db.sh logs <db>
# <db>: postgres | mariadb | mongo | neo4j
set -euo pipefail
cd "$(dirname "$0")"

cmd=${1:-}; db=${2:-}
case "$db" in postgres|mariadb|mongo|neo4j) ;; *) sed -n '2,7p' "$0"; exit 1 ;; esac

dc() { docker compose --profile "$db" "$@"; }

case "$cmd" in
  up)   dc up -d --wait ;;
  down) dc down -v ;;
  stop) dc down ;;
  logs) dc logs -f ;;
  *)    sed -n '2,7p' "$0"; exit 1 ;;
esac
