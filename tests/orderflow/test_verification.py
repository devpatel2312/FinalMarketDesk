"""Prompt 8 verification gaps: the shared Nubra history limiter and the retry of a live market whose
start failed (venue outage at startup)."""
from __future__ import annotations

import asyncio

from app.orderflow.config import load_settings

S = load_settings()


def test_nubra_source_uses_the_shared_history_limiter():
    from app.orderflow.sources.nubra import NubraSource

    class AppLimiter:                                     # stands in for app.backfill.RateLimiter (same interface)
        async def acquire(self):
            return None
    lim = AppLimiter()
    assert NubraSource(S, history_limiter=lim)._hist is lim
    assert NubraSource(S)._hist is not lim


def test_live_market_retries_after_a_start_failure(monkeypatch, tmp_path):
    """A venue outage at startup is retried with backoff instead of leaving the market down."""
    from app.orderflow.service import OrderFlowService, Runtime
    from app.orderflow.sources import nubra as nmod
    calls = {"n": 0}

    async def flaky_start(self):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("api timed out")
        raise asyncio.CancelledError                # second attempt reached: stop the test here

    monkeypatch.setattr(nmod.NubraSource, "start", flaky_start)
    real_sleep = asyncio.sleep
    waits = []

    async def fast_sleep(s):
        waits.append(s)
        await real_sleep(0)
    monkeypatch.setattr(asyncio, "sleep", fast_sleep)

    async def go():
        svc = OrderFlowService(S, data_dir=tmp_path, markets=("india",))
        rt = Runtime("india", "live")
        try:
            await svc._start_live(rt)
        except asyncio.CancelledError:
            pass
        return rt
    rt = asyncio.run(go())
    assert calls["n"] == 2 and waits.count(1) == 60 and rt.attempts == 1 and "retrying in 60s" in (rt.error or "")
