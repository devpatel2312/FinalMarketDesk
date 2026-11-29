"""Env tagging (PROD vs UAT), WAL replay, spill under backpressure, mock-mode isolation."""
import asyncio

import pytest

from app.instruments import EnvMismatch, load_cache, save_cache
from app.models import Event, Instrument
from app.pipeline import Pipeline
from app.storage.clickhouse import ClickHouseStore, MockIsolationError
from app.storage.memory import MemoryStore
from app.wal import Wal, WalEnvMismatch


def ev(env="PROD", i=0, kind="tick"):
    return Event(f"NSE:NIFTY:FUT:2026-12-29", env, "nubra", 1_764_300_000_000 + i, 1_764_300_000_000 + i, kind,
                 {"ltp": 24000.0 + i, "volume": 100 + i})


def test_instrument_cache_env_mismatch(tmp_path):
    p = tmp_path / "instruments.json"
    save_cache(p, "UAT", [Instrument("NSE:NIFTY", "nubra", "NSE", "index", "NIFTY", "NIFTY", ref_id=7)])
    assert load_cache(p, "UAT")[0][0].ref_id == 7
    with pytest.raises(EnvMismatch, match="ref_ids differ"):
        load_cache(p, "PROD")


def test_wal_segment_env_mismatch_refuses_boot(tmp_path):
    Wal(tmp_path, "UAT").append([ev("UAT").to_wire()])
    with pytest.raises(WalEnvMismatch):
        Wal(tmp_path, "PROD").check_env()


def test_pipeline_and_store_refuse_foreign_env(tmp_path):
    store = MemoryStore("PROD")
    p = Pipeline(store, Wal(tmp_path, "PROD"), "PROD")
    with pytest.raises(ValueError):
        p.put(ev("UAT"))
    with pytest.raises(ValueError):
        asyncio.run(store.insert_events([ev("UAT")]))


def test_mock_never_writes_real_clickhouse():
    with pytest.raises(MockIsolationError):
        ClickHouseStore("http://localhost:8123/market", "MOCK", {})
    with pytest.raises(MockIsolationError):
        ClickHouseStore("http://localhost:8123/market", "PROD", {}, mock=True)


def test_mock_recorder_uses_memory_store(mock_settings):
    from app.core import Recorder
    rec = Recorder(mock_settings)
    assert rec.store.name == "memory" and rec.env == "MOCK"
    assert "MOCK" in str(rec.wal.dir)


def test_wal_replay_after_crash(tmp_path):
    wal = Wal(tmp_path, "PROD")
    wal.append([ev(i=i).to_wire() for i in range(5)])          # written, never confirmed (crash)
    (tmp_path / "torn.part").write_bytes(b"partial")             # torn write
    store = MemoryStore("PROD")
    p = Pipeline(store, Wal(tmp_path, "PROD"), "PROD")
    assert asyncio.run(p.replay(boot=True)) == 1
    assert store.inserted == 5
    assert not list(tmp_path.glob("*.wal")) and not list(tmp_path.glob("*.part"))


def test_failed_insert_keeps_segment_and_retries(tmp_path):
    store = MemoryStore("PROD")
    store.fail_next = 1
    p = Pipeline(store, Wal(tmp_path, "PROD"), "PROD")
    for i in range(10):
        p.put(ev(i=i))

    async def go():
        with pytest.raises(ConnectionError):
            await p.flush()
        assert len(list(tmp_path.glob("*.wal"))) == 1 and store.inserted == 0
        await p.flush()                       # next round replays the kept segment

    asyncio.run(go())
    assert store.inserted == 10 and not list(tmp_path.glob("*.wal"))


def test_buffer_cap_spills_to_wal_and_bounds_memory(tmp_path):
    store = MemoryStore("PROD")
    p = Pipeline(store, Wal(tmp_path, "PROD"), "PROD", cap_bytes=2000)
    for i in range(100):
        p.put(ev(i=i))
    assert p.buf_bytes < 2000 and p.stats["spilled_batches"] >= 1
    assert list(tmp_path.glob("*.wal"))
    asyncio.run(p.flush())
    assert store.inserted == 100 and not list(tmp_path.glob("*.wal"))


def test_put_never_awaits():
    import inspect
    assert not inspect.iscoroutinefunction(Pipeline.put)
