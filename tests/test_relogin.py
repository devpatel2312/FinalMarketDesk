"""A failed Nubra login is tried again after a while, or at once from the Home page."""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

from app import core as core_mod
from app import settings
from app.core import LiveCore


def make(fail_first: int, gate: threading.Event | None = None):
    core = LiveCore(settings.load())
    calls = []

    def login(reason):
        calls.append(reason)
        if gate is not None:
            gate.wait(5)
        if len(calls) <= fail_first:
            raise RuntimeError("no answer")
        core.session.sdk = object()
    core.session = SimpleNamespace(sdk=None, login=login, status=lambda: {"logged_in": core.session.sdk is not None})
    core.master.load = lambda: None
    return core, calls


async def until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "timed out"
        await asyncio.sleep(0.01)


def test_the_button_tries_again_at_once():
    core, calls = make(fail_first=1)

    async def go():
        boot = asyncio.create_task(core._boot())
        await until(lambda: core.boot["state"] == "waiting")
        assert len(calls) == 1 and not core.nubra_ready and "login" in core.errors
        assert 50 < core.boot["retry_at"] / 1000 - time.time() <= 60
        assert core.relogin()["state"] == "running"
        core.relogin()                                                   # clicked twice: one login
        await asyncio.wait_for(boot, 5)
        assert len(calls) == 2 and core.nubra_ready and "login" not in core.errors
        assert core.status()["boot"] == {"state": "ready", "retry_at": None}
    asyncio.run(go())


def test_the_button_also_works_while_logged_in():
    core, calls = make(fail_first=0)
    loads = []
    core.master.load = lambda: loads.append(1)

    async def go():
        await core._boot()
        assert core.relogin()["state"] == "running" and core.nubra_ready           # pages go on meanwhile
        core.relogin()                                                             # clicked twice: one login
        await until(lambda: core.boot["state"] == "ready")
        assert len(calls) == 2 and len(loads) == 1                                 # the contract list is there already
        await core.stop()
    asyncio.run(go())


def test_it_still_tries_again_by_itself_and_a_second_failure_can_be_clicked_too(monkeypatch):
    core, calls = make(fail_first=2)

    async def go():
        boot = asyncio.create_task(core._boot())
        for n in (1, 2):
            await until(lambda: len(calls) == n and core.boot["state"] == "waiting")
            core.relogin()
        await asyncio.wait_for(boot, 5)
        assert len(calls) == 3 and core.nubra_ready
    asyncio.run(go())


def test_a_login_that_still_runs_is_not_started_twice(monkeypatch):
    gate = threading.Event()
    core, calls = make(fail_first=0, gate=gate)
    real = asyncio.wait_for
    monkeypatch.setattr(core_mod.asyncio, "wait_for", lambda f, timeout: real(f, 0.05 if timeout == 180 else timeout))

    async def go():
        boot = asyncio.create_task(core._boot())
        await until(lambda: core.boot["state"] == "waiting")             # no answer in time, but the login still runs
        core.relogin()
        gate.set()
        await until(lambda: core.boot["state"] != "running")
        core.relogin()
        await real(boot, 5)
        assert len(calls) == 1 and core.nubra_ready
    asyncio.run(go())
