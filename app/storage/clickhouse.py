"""ClickHouse store (clickhouse-connect async client).

Inserts use async_insert=1 with wait_for_async_insert=1: the call returns only once ClickHouse
has durably written the rows, which is what lets the pipeline delete the matching WAL segment.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from urllib.parse import urlparse

from ..candles import TIMEFRAMES
from ..models import Event
from .base import ANCHOR_COLS, DEPTH_COLS, GAP_COLS, SR_EVENT_COLS, SR_SAMPLE_COLS, TICK_COLS, split
from .schema import ddl, retention_alters

log = logging.getLogger("clickhouse")
INSERT_SETTINGS = {"async_insert": 1, "wait_for_async_insert": 1}


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def _ms(dt) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


class MockIsolationError(RuntimeError):
    pass


class ClickHouseStore:
    name = "clickhouse"

    def __init__(self, url: str, env: str, retention: dict, mock: bool = False):
        if mock or env == "MOCK":
            raise MockIsolationError("Mock data must never be written to the real ClickHouse tables")
        u = urlparse(url or "http://default:@localhost:8123/market")
        self.database = (u.path or "/market").strip("/") or "market"
        self.conn = dict(host=u.hostname or "localhost", port=u.port or 8123, username=u.username or "default",
                         password=u.password or "", secure=u.scheme == "https")
        self.env = env
        self.retention = retention
        self.client = None

    async def init(self) -> None:
        import clickhouse_connect
        self.client = await clickhouse_connect.get_async_client(**self.conn)
        for stmt in ddl(self.database, self.retention):
            await self.client.command(stmt)
        for stmt in retention_alters(self.database, self.retention):
            try:
                await self.client.command(stmt)
            except Exception as e:   # REMOVE TTL on a table without TTL
                log.debug("ttl: %s", e)

    async def _q(self, sql: str, params: dict | None = None):
        r = await self.client.query(sql, parameters=params or {})
        return r.result_rows

    # ------------------------------------------------------------ inserts
    async def insert_events(self, events: list[Event]) -> int:
        ticks, depth = split(events)
        db = self.database
        if ticks:
            rows = [(*r[:4], _dt(r[4]), _dt(r[5]), *r[6:]) for r in ticks]
            await self.client.insert(f"{db}.ticks", rows, column_names=TICK_COLS, settings=INSERT_SETTINGS)
        if depth:
            rows = [(r[0], r[1], _dt(r[2]), *r[3:]) for r in depth]
            await self.client.insert(f"{db}.depth", rows, column_names=DEPTH_COLS, settings=INSERT_SETTINGS)
        return len(events)

    async def insert_anchors(self, rows: list[dict]) -> None:
        if rows:
            data = [[datetime.fromisoformat(r["trade_date"]).date() if k == "trade_date" else
                     _dt(r["ts"]) if k == "ts" else r.get(k) or 0 if k not in ("env", "instrument_id", "kind")
                     else r[k] for k in ANCHOR_COLS] for r in rows]
            await self.client.insert(f"{self.database}.anchors", data, column_names=ANCHOR_COLS,
                                     settings=INSERT_SETTINGS)

    async def insert_gaps(self, rows: list[dict]) -> None:
        if rows:
            data = [[_dt(r[k]) if k in ("start", "end") else r[k] for k in GAP_COLS] for r in rows]
            await self.client.insert(f"{self.database}.gaps", data, column_names=GAP_COLS)

    async def insert_backfill(self, rows: list[dict]) -> None:
        if rows:
            cols = ("env", "instrument_id", "tf", "bucket", "o", "h", "l", "c", "v", "oi")
            data = [[_dt(r["t"]) if k == "bucket" else r.get(k, 0) for k in cols] for r in rows]
            await self.client.insert(f"{self.database}.candles_backfill", data, column_names=cols)

    # ------------------------------------------------------------ queries
    async def candles(self, env, iid, tf, frm, to, limit):
        if tf not in TIMEFRAMES:
            raise ValueError("bad tf")
        db = self.database
        sql = f"""
        WITH rec AS (
          SELECT bucket, argMinMerge(o) o, max(h) h, min(l) l, argMaxMerge(c) c, max(vc) vc,
                 argMaxMerge(oi) oi, 0 bf
          FROM {db}.candles_{tf} WHERE env={{env:String}} AND instrument_id={{iid:String}}
            AND bucket >= fromUnixTimestamp64Milli({{frm:Int64}}) AND bucket < fromUnixTimestamp64Milli({{to:Int64}})
          GROUP BY bucket),
        bf AS (
          SELECT bucket, argMax(o, bucket) o, max(h) h, min(l) l, argMax(c, bucket) c, max(v) vc, max(oi) oi, 1 bf
          FROM {db}.candles_backfill WHERE env={{env:String}} AND instrument_id={{iid:String}} AND tf={{tf:String}}
            AND bucket >= fromUnixTimestamp64Milli({{frm:Int64}}) AND bucket < fromUnixTimestamp64Milli({{to:Int64}})
            AND bucket NOT IN (SELECT bucket FROM rec)
          GROUP BY bucket)
        SELECT toUnixTimestamp64Milli(bucket), o, h, l, c,
               greatest(vc - lagInFrame(vc, 1, vc) OVER (ORDER BY bucket ROWS BETWEEN 1 PRECEDING AND CURRENT ROW), 0) v,
               oi, bf
        FROM (SELECT * FROM rec UNION ALL SELECT * FROM bf) ORDER BY bucket DESC LIMIT {{lim:UInt32}}"""
        rows = await self._q(sql, {"env": env, "iid": iid, "frm": frm, "to": to, "tf": tf, "lim": limit})
        return [{"t": r[0], "o": r[1], "h": r[2], "l": r[3], "c": r[4], "v": r[5], "oi": r[6], "bf": r[7]}
                for r in reversed(rows)]

    async def series(self, env, ids, frm, to, res_s):
        sql = f"""SELECT instrument_id, toUnixTimestamp64Milli(toStartOfInterval(ts, INTERVAL {{res:UInt32}} SECOND)) b,
                 argMax(ltp, ts), argMax(volume, ts), argMax(oi, ts), argMax(bid, ts), argMax(ask, ts),
                 argMax(iv, ts), argMax(delta, ts), argMax(gamma, ts), argMax(theta, ts), argMax(vega, ts)
          FROM {self.database}.ticks
          WHERE env={{env:String}} AND instrument_id IN {{ids:Array(String)}}
            AND ts >= fromUnixTimestamp64Milli({{frm:Int64}}) AND ts < fromUnixTimestamp64Milli({{to:Int64}})
          GROUP BY instrument_id, b ORDER BY instrument_id, b"""
        rows = await self._q(sql, {"env": env, "ids": ids, "frm": frm, "to": to, "res": res_s})
        keys = ("ltp", "volume", "oi", "bid", "ask", "iv", "delta", "gamma", "theta", "vega")
        out: dict[str, list] = {i: [] for i in ids}
        for r in rows:
            out[r[0]].append([r[1], dict(zip(keys, r[2:]))])
        return out

    async def last_rows_before(self, env, before_ms, after_ms):
        sql = f"""SELECT instrument_id, toUnixTimestamp64Milli(max(ts)), argMax(ltp, ts), argMax(oi, ts),
                 argMax(volume, ts), argMax(bid, ts), argMax(ask, ts), argMax(iv, ts), argMax(delta, ts),
                 argMax(gamma, ts), argMax(theta, ts), argMax(vega, ts)
          FROM {self.database}.ticks WHERE env={{env:String}}
            AND ts BETWEEN fromUnixTimestamp64Milli({{a:Int64}}) AND fromUnixTimestamp64Milli({{b:Int64}})
          GROUP BY instrument_id"""
        keys = ("ts", "ltp", "oi", "volume", "bid", "ask", "iv", "delta", "gamma", "theta", "vega")
        return {r[0]: dict(zip(keys, r[1:])) for r in await self._q(sql, {"env": env, "a": after_ms, "b": before_ms})}

    async def depth_history(self, env, iid, frm, to):
        sql = f"""SELECT toUnixTimestamp64Milli(ts), bid_px, bid_qty, bid_n, ask_px, ask_qty, ask_n, ltp
          FROM {self.database}.depth WHERE env={{env:String}} AND instrument_id={{iid:String}}
            AND ts BETWEEN fromUnixTimestamp64Milli({{frm:Int64}}) AND fromUnixTimestamp64Milli({{to:Int64}})
          ORDER BY ts"""
        keys = ("ts", "bid_px", "bid_qty", "bid_n", "ask_px", "ask_qty", "ask_n", "ltp")
        return [dict(zip(keys, r)) for r in await self._q(sql, {"env": env, "iid": iid, "frm": frm, "to": to})]

    async def anchors_for(self, env, trade_date):
        cols = ", ".join(c if c != "ts" else "toUnixTimestamp64Milli(ts)" for c in ANCHOR_COLS)
        sql = f"SELECT {cols} FROM {self.database}.anchors FINAL WHERE env={{env:String}} AND trade_date={{d:Date}}"
        rows = await self._q(sql, {"env": env, "d": trade_date})
        return [{**dict(zip(ANCHOR_COLS, r)), "trade_date": str(r[0])} for r in rows]

    async def gaps(self, env, limit):
        sql = f"""SELECT env, source, shard, toUnixTimestamp64Milli(start), toUnixTimestamp64Milli(end), reason, backfilled
          FROM {self.database}.gaps WHERE env={{env:String}} ORDER BY start DESC LIMIT {{n:UInt32}}"""
        return [dict(zip(GAP_COLS, r)) for r in await self._q(sql, {"env": env, "n": limit})]

    async def recorded_dates(self, env, prefix):
        sql = f"""SELECT DISTINCT toString(toDate(ts, 'Asia/Kolkata')) d FROM {self.database}.ticks
          WHERE env={{env:String}} AND startsWith(instrument_id, {{p:String}}) ORDER BY d DESC LIMIT 400"""
        return [r[0] for r in await self._q(sql, {"env": env, "p": prefix})]

    async def count_day(self, env, day, source):
        sql = f"""SELECT count() FROM {self.database}.ticks WHERE env={{env:String}} AND source={{s:String}}
          AND toDate(ts, 'Asia/Kolkata') = {{d:Date}}"""
        rows = await self._q(sql, {"env": env, "s": source, "d": day})
        return int(rows[0][0]) if rows else 0

    async def mark_day(self, env, day, group, rows, complete):
        await self.client.insert(f"{self.database}.recording_days",
                                 [[env, datetime.fromisoformat(day).date(), group, rows, int(complete)]],
                                 column_names=("env", "day", "grp", "rows", "complete"))

    async def recording_days(self, env, limit):
        sql = f"""SELECT toString(day), grp, rows, complete FROM {self.database}.recording_days FINAL
          WHERE env={{env:String}} ORDER BY day DESC LIMIT {{n:UInt32}}"""
        return [{"day": r[0], "group": r[1], "rows": r[2], "complete": bool(r[3])}
                for r in await self._q(sql, {"env": env, "n": limit})]

    async def stats(self, env):
        sql = """SELECT table, partition, sum(rows), sum(bytes_on_disk) FROM system.parts
          WHERE database={db:String} AND active GROUP BY table, partition ORDER BY table, partition"""
        tables: dict[str, list] = {}
        for t, p, n, b in await self._q(sql, {"db": self.database}):
            if t.startswith(".inner"):
                continue
            day = f"{p[:4]}-{p[4:6]}-{p[6:8]}" if len(p) == 8 else p
            tables.setdefault(t, []).append({"day": day, "rows": int(n), "bytes": int(b)})
        return {"engine": "clickhouse", "database": self.database, "tables": tables}

    async def _insert_dicts(self, table: str, cols: tuple, rows: list[dict]) -> None:
        if not rows:
            return
        data = []
        for r in rows:
            row = []
            for c in cols:
                v = r.get(c)
                if c == "trade_date":
                    v = datetime.fromisoformat(v).date()
                elif c == "ts":
                    v = _dt(v)
                row.append(v)
            data.append(row)
        await self.client.insert(f"{self.database}.{table}", data, column_names=cols, settings=INSERT_SETTINGS)

    async def insert_sr_events(self, rows: list[dict]) -> None:
        clean = [{**r, "reason": r.get("reason") or "", "lean": r.get("lean") or "", "flags": r.get("flags") or 0,
                  "metric_used": r.get("metric_used") or "", "state_code": r.get("state_code") or ""} for r in rows]
        await self._insert_dicts("sr_events", SR_EVENT_COLS, clean)

    async def insert_sr_samples(self, rows: list[dict]) -> None:
        await self._insert_dicts("sr_samples", SR_SAMPLE_COLS, rows)

    async def _sr_query(self, table: str, cols: tuple, env, symbol, expiry, trade_date) -> list[dict]:
        sel = ", ".join("toUnixTimestamp64Milli(ts)" if c == "ts" else "toString(trade_date)" if c == "trade_date"
                        else "toString(kind)" if c == "kind" else c for c in cols)
        sql = (f"SELECT {sel} FROM {self.database}.{table} WHERE env={{env:String}} AND symbol={{s:String}} "
               "AND expiry={e:String} AND trade_date={d:Date} ORDER BY ts")
        rows = await self._q(sql, {"env": env, "s": symbol, "e": expiry, "d": trade_date})
        return [dict(zip(cols, r)) for r in rows]

    async def sr_events(self, env, symbol, expiry, trade_date):
        return await self._sr_query("sr_events", SR_EVENT_COLS, env, symbol, expiry, trade_date)

    async def sr_samples(self, env, symbol, expiry, trade_date):
        return await self._sr_query("sr_samples", SR_SAMPLE_COLS, env, symbol, expiry, trade_date)

    async def command(self, sql: str):
        return await self.client.command(sql)

    async def close(self) -> None:
        if self.client is not None:
            await self.client.close()
