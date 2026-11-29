#!/usr/bin/env sh
# Archive one day of ticks/depth to Parquet on S3 / Cloudflare R2 before retention drops it.
#   S3_URL=https://<account>.r2.cloudflarestorage.com/<bucket>  S3_KEY=... S3_SECRET=... ./scripts/archive.sh 2026-01-15
set -eu
DAY=${1:?usage: archive.sh YYYY-MM-DD}
P=$(echo "$DAY" | tr -d -)
for T in ticks depth; do
  docker compose exec -T clickhouse clickhouse-client --user recorder --password "$(grep ^CLICKHOUSE_PASSWORD= .env | cut -d= -f2-)" --query "
    INSERT INTO FUNCTION s3('${S3_URL}/${T}/${DAY}.parquet', '${S3_KEY}', '${S3_SECRET}', 'Parquet')
    SELECT * FROM market.${T} WHERE _partition_id = '${P}' SETTINGS s3_truncate_on_insert = 1"
  echo "archived ${T} ${DAY}"
done
