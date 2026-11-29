#!/usr/bin/env sh
# One-command backup:   ./scripts/backup.sh            -> market-YYYYmmdd-HHMM.zip in the ch-backups volume
# Also copies the app volume (WAL, schedules, token dir) to ./backups/app-<stamp>.tgz
set -eu
STAMP=$(date +%Y%m%d-%H%M)
DC="docker compose"
$DC exec -T clickhouse clickhouse-client --user recorder --password "$(grep ^CLICKHOUSE_PASSWORD= .env | cut -d= -f2-)" \
  --query "BACKUP DATABASE market TO Disk('backups', 'market-$STAMP.zip')"
mkdir -p backups
$DC exec -T app tar czf - -C /app data > "backups/app-$STAMP.tgz"
echo "ClickHouse backup: market-$STAMP.zip (volume ch-backups)  App data: backups/app-$STAMP.tgz"
