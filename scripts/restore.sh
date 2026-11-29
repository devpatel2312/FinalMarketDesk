#!/usr/bin/env sh
# One-command restore:  ./scripts/restore.sh market-YYYYmmdd-HHMM.zip [backups/app-<stamp>.tgz]
# Stops the app, restores the ClickHouse database (replacing it) and optionally the app data volume.
set -eu
[ $# -ge 1 ] || { echo "usage: $0 <clickhouse-backup.zip> [app-data.tgz]"; exit 1; }
DC="docker compose"
$DC stop app
$DC exec -T clickhouse clickhouse-client --user recorder --password "$(grep ^CLICKHOUSE_PASSWORD= .env | cut -d= -f2-)" \
  --query "DROP DATABASE IF EXISTS market SYNC"
$DC exec -T clickhouse clickhouse-client --user recorder --password "$(grep ^CLICKHOUSE_PASSWORD= .env | cut -d= -f2-)" \
  --query "RESTORE DATABASE market FROM Disk('backups', '$1')"
if [ $# -ge 2 ]; then
  $DC run --rm -T --entrypoint sh app -c "rm -rf /app/data/* && tar xzf - -C /app" < "$2"
fi
$DC start app
echo "Restored $1"
