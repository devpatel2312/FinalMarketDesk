"""ClickHouse DDL. Codecs and ORDER BY are starting points - tune them from `GET /api/stats`
after a week of real data (see README "Sizing")."""
from __future__ import annotations

from ..candles import TIMEFRAMES


def _ttl(col: str, days: int) -> str:
    return f"TTL toDate({col}) + INTERVAL {int(days)} DAY DELETE" if days else ""


def ddl(db: str, retention: dict) -> list[str]:
    t_ticks = _ttl("ts", retention.get("ticks", 365))
    t_depth = _ttl("ts", retention.get("depth", 30))
    t_candles = _ttl("bucket", retention.get("candles", 0))
    out = [
        f"CREATE DATABASE IF NOT EXISTS {db}",
        f"""CREATE TABLE IF NOT EXISTS {db}.ticks (
            instrument_id LowCardinality(String),
            env LowCardinality(String),
            source LowCardinality(String),
            kind Enum8('tick'=1, 'snapshot'=2, 'greeks'=3),
            ts DateTime64(3, 'UTC') CODEC(DoubleDelta, ZSTD(1)),
            ts_received DateTime64(3, 'UTC') CODEC(DoubleDelta, ZSTD(1)),
            ltp Float64 CODEC(Gorilla, ZSTD(1)), ltq Float64 CODEC(ZSTD(1)),
            volume Float64 CODEC(DoubleDelta, ZSTD(1)), oi Float64 CODEC(DoubleDelta, ZSTD(1)),
            bid Float64 CODEC(Gorilla, ZSTD(1)), ask Float64 CODEC(Gorilla, ZSTD(1)),
            bq Float64 CODEC(ZSTD(1)), aq Float64 CODEC(ZSTD(1)),
            iv Float32 CODEC(Gorilla, ZSTD(1)), delta Float32 CODEC(Gorilla, ZSTD(1)),
            gamma Float32 CODEC(Gorilla, ZSTD(1)), theta Float32 CODEC(Gorilla, ZSTD(1)),
            vega Float32 CODEC(Gorilla, ZSTD(1))
        ) ENGINE = MergeTree PARTITION BY toYYYYMMDD(ts) ORDER BY (env, instrument_id, ts) {t_ticks}""",
        f"""CREATE TABLE IF NOT EXISTS {db}.depth (
            instrument_id LowCardinality(String), env LowCardinality(String),
            ts DateTime64(3, 'UTC') CODEC(DoubleDelta, ZSTD(1)),
            bid_px Array(Float32) CODEC(ZSTD(3)), bid_qty Array(Float64) CODEC(ZSTD(3)), bid_n Array(UInt16) CODEC(ZSTD(3)),
            ask_px Array(Float32) CODEC(ZSTD(3)), ask_qty Array(Float64) CODEC(ZSTD(3)), ask_n Array(UInt16) CODEC(ZSTD(3)),
            ltp Float64 CODEC(Gorilla, ZSTD(1)), volume Float64 CODEC(DoubleDelta, ZSTD(1))
        ) ENGINE = MergeTree PARTITION BY toYYYYMMDD(ts) ORDER BY (env, instrument_id, ts) {t_depth}""",
        # depth quantities are fractional for crypto (0.005 BTC): tables created by older versions stored
        # whole numbers (UInt32) and truncated them to 0 - widen in place (a no-op once done)
        f"ALTER TABLE {db}.depth MODIFY COLUMN IF EXISTS bid_qty Array(Float64) CODEC(ZSTD(3))",
        f"ALTER TABLE {db}.depth MODIFY COLUMN IF EXISTS ask_qty Array(Float64) CODEC(ZSTD(3))",
        f"""CREATE TABLE IF NOT EXISTS {db}.anchors (
            trade_date Date, env LowCardinality(String), instrument_id LowCardinality(String),
            kind Enum8('prev_close'=1, 'day_open'=2), ts DateTime64(3, 'UTC'),
            ltp Float64, oi Float64, volume Float64, bid Float64, ask Float64,
            iv Float32, delta Float32, gamma Float32, theta Float32, vega Float32, flags UInt16,
            version UInt64 DEFAULT toUnixTimestamp64Milli(now64())
        ) ENGINE = ReplacingMergeTree(version) PARTITION BY toYYYYMM(trade_date)
          ORDER BY (env, trade_date, instrument_id, kind)""",
        f"""CREATE TABLE IF NOT EXISTS {db}.gaps (
            env LowCardinality(String), source LowCardinality(String), shard String,
            start DateTime64(3, 'UTC'), end DateTime64(3, 'UTC'), reason String, backfilled UInt8
        ) ENGINE = MergeTree ORDER BY (env, start)""",
        f"""CREATE TABLE IF NOT EXISTS {db}.instruments (
            env LowCardinality(String), trade_date Date, instrument_id String, source LowCardinality(String),
            kind LowCardinality(String), underlying LowCardinality(String), symbol String, ref_id Nullable(Int64),
            expiry Nullable(Date), strike Nullable(Float64), option_type LowCardinality(Nullable(String)),
            lot_size UInt32, depth_levels UInt8
        ) ENGINE = ReplacingMergeTree ORDER BY (env, trade_date, instrument_id)""",
        f"""CREATE TABLE IF NOT EXISTS {db}.recording_days (
            env LowCardinality(String), day Date, grp String, rows UInt64, complete UInt8,
            version UInt64 DEFAULT toUnixTimestamp64Milli(now64())
        ) ENGINE = ReplacingMergeTree(version) ORDER BY (env, day, grp)""",
        f"""CREATE TABLE IF NOT EXISTS {db}.candles_backfill (
            env LowCardinality(String), instrument_id LowCardinality(String), tf LowCardinality(String),
            bucket DateTime64(3, 'UTC'), o Float64, h Float64, l Float64, c Float64, v Float64, oi Float64
        ) ENGINE = ReplacingMergeTree ORDER BY (env, instrument_id, tf, bucket)""",
        # 1-second spot/underlying series used for chain playback (basis + ATM at any second)
        f"""CREATE TABLE IF NOT EXISTS {db}.spot_1s (
            env LowCardinality(String), instrument_id LowCardinality(String), bucket DateTime('UTC'),
            ltp AggregateFunction(argMax, Float64, DateTime64(3, 'UTC'))
        ) ENGINE = AggregatingMergeTree PARTITION BY toYYYYMMDD(bucket) ORDER BY (env, instrument_id, bucket) {t_ticks.replace('ts', 'bucket')}""",
        f"""CREATE MATERIALIZED VIEW IF NOT EXISTS {db}.mv_spot_1s TO {db}.spot_1s AS
            SELECT env, instrument_id, toStartOfSecond(ts) AS bucket, argMaxState(ltp, ts) AS ltp
            FROM {db}.ticks WHERE kind != 'greeks' AND ltp > 0 AND
              (match(instrument_id, '^(NSE|BSE):[A-Z&-]+$') OR startsWith(instrument_id, 'BINANCE:SPOT'))
            GROUP BY env, instrument_id, bucket""",
    ]
    # support / resistance engine (docs/sr-engine-spec.md): small tables, kept forever
    out += [
        f"""CREATE TABLE IF NOT EXISTS {db}.sr_events (
            trade_date Date, env LowCardinality(String), symbol LowCardinality(String), expiry LowCardinality(String),
            side LowCardinality(String), ts DateTime64(3, 'UTC'),
            kind Enum8('BASELINE'=1, 'LEADER_CHANGE'=2, 'LEAN_CHANGE'=3, 'CHALLENGER_ENTER'=4, 'CHALLENGER_EXIT'=5,
                       'RETAKE'=6, 'CONFUSION_START'=7, 'CONFUSION_END'=8),
            strike Nullable(Float64), metric_used LowCardinality(String), oi Float64, volume Float64,
            pct_oi Float64, pct_vol Float64, state_code LowCardinality(String), score Int8, lean LowCardinality(String),
            up_strike Nullable(Float64), up_pct Nullable(Float64), down_strike Nullable(Float64), down_pct Nullable(Float64),
            level UInt8, price Nullable(Float64), reason String, flags UInt16
        ) ENGINE = MergeTree PARTITION BY toYYYYMM(trade_date) ORDER BY (env, symbol, expiry, trade_date, ts)""",
        f"""CREATE TABLE IF NOT EXISTS {db}.sr_samples (
            trade_date Date, env LowCardinality(String), symbol LowCardinality(String), expiry LowCardinality(String),
            side LowCardinality(String), ts DateTime64(3, 'UTC'), leader_strike Float64, leader_pct Float64,
            c1_strike Nullable(Float64), c1_pct Nullable(Float64), c2_strike Nullable(Float64), c2_pct Nullable(Float64),
            c3_strike Nullable(Float64), c3_pct Nullable(Float64), price Nullable(Float64)
        ) ENGINE = MergeTree PARTITION BY toYYYYMM(trade_date) ORDER BY (env, symbol, expiry, trade_date, ts)""",
    ]
    for tf, secs in TIMEFRAMES.items():
        if secs < 86400:
            b = f"toStartOfInterval(ts, INTERVAL {secs} SECOND)"
        else:   # 1d: IST day for India, UTC day for crypto
            b = "if(source = 'binance', toDateTime64(toStartOfDay(ts, 'UTC'), 3, 'UTC'), " \
                "toDateTime64(toStartOfDay(ts, 'Asia/Kolkata'), 3, 'UTC'))"
        out += [
            f"""CREATE TABLE IF NOT EXISTS {db}.candles_{tf} (
                env LowCardinality(String), instrument_id LowCardinality(String), bucket DateTime64(3, 'UTC'),
                o AggregateFunction(argMin, Float64, DateTime64(3, 'UTC')),
                h SimpleAggregateFunction(max, Float64), l SimpleAggregateFunction(min, Float64),
                c AggregateFunction(argMax, Float64, DateTime64(3, 'UTC')),
                vc SimpleAggregateFunction(max, Float64),
                oi AggregateFunction(argMax, Float64, DateTime64(3, 'UTC')),
                n SimpleAggregateFunction(sum, UInt64)
            ) ENGINE = AggregatingMergeTree PARTITION BY toYYYYMM(bucket)
              ORDER BY (env, instrument_id, bucket) {t_candles}""",
            f"""CREATE MATERIALIZED VIEW IF NOT EXISTS {db}.mv_candles_{tf} TO {db}.candles_{tf} AS
                SELECT env, instrument_id, {b} AS bucket,
                       argMinState(ltp, ts) AS o, max(ltp) AS h, min(ltp) AS l, argMaxState(ltp, ts) AS c,
                       max(volume) AS vc, argMaxState(oi, ts) AS oi, count() AS n
                FROM {db}.ticks WHERE ltp > 0 AND kind != 'greeks'
                GROUP BY env, instrument_id, bucket""",
        ]
    return out


def retention_alters(db: str, retention: dict) -> list[str]:
    """Re-apply TTLs when config changes (CREATE IF NOT EXISTS keeps the old ones)."""
    out = []
    for table, col, key in (("ticks", "ts", "ticks"), ("depth", "ts", "depth")):
        days = retention.get(key, 0)
        out.append(f"ALTER TABLE {db}.{table} " + (f"MODIFY TTL toDate({col}) + INTERVAL {int(days)} DAY"
                                                    if days else "REMOVE TTL"))
    return out
