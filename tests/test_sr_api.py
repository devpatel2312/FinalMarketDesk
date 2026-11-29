"""S/R Story builder, API endpoints, WS 'sr' channel and restart recovery (mock mode)."""
import time

import orjson
import pytest
from fastapi.testclient import TestClient

from app.sr_engine import SRConfig, SREngine
from app.sr_story import build_story, verdict
from tests.test_sr_engine import DAY, PRICE, STRIKES, Clock, chain, step


def run_blood_bath_day():
    e = SREngine("NIFTY", DAY, "spot", "TEST", SRConfig(min_hold_s=0))
    e.set_step(STRIKES)
    clk = Clock()
    log = []
    log += step(e, clk, {23900: (1000, 1000), 23800: (820, 820)}, {24200: (1000, 1000)})                # WTB
    log += step(e, clk, {23900: (1000, 1000), 23800: (1100, 1100)}, {24200: (1000, 1000)}, secs=600)    # blood bath
    log += step(e, clk, {23900: (500, 500), 23800: (1100, 1100), 23700: (900, 900)}, {24200: (1000, 1000)}, secs=900)
    return e, clk, log


def test_story_path_counters_and_verdict():
    e, clk, log = run_blood_bath_day()
    st = build_story(log, [], clk.t, e._step)
    path = [p["state"] for p in st["state_path"]["S"]]
    assert path == ["S_WTB", "S_BLOOD_BATH", "S_BLOOD_BATH_X"]
    assert st["counters"]["blood_bath_level"] == 2 and st["counters"]["shifts"]["S"] == 1
    assert sum(st["counters"]["time_in_state"].values()) > 0
    v = st["verdict"]
    assert "moved down 2 strikes to 23,800" in v and "(blood bath)" in v
    assert "WTB again at 23,700" in v and "level 2" in v
    assert st["strike_steps"]["S"][-1][1] == 23800


def test_verdict_when_nothing_happened():
    e = SREngine("NIFTY", DAY, "spot", "TEST", SRConfig(min_hold_s=0))
    c, p = chain({23900: (1000, 1000)}, {24200: (1000, 1000)})
    base = e.seed_baseline(c, p, PRICE, 1, DAY)
    assert "Support held at 23,900 (strong support)" in verdict(base, 50)
    assert verdict([], 50).startswith("No support/resistance data")


@pytest.fixture
def client(mock_settings):
    from app.main import create_app
    with TestClient(create_app(mock_settings)) as c:
        time.sleep(3.5)
        yield c


def test_sr_current_and_story_endpoints(client):
    exp = client.get("/api/expiries", params={"symbol": "NIFTY"}).json()[0]
    r = client.get("/api/sr/current", params={"symbol": "NIFTY", "expiry": exp})
    assert r.status_code == 200, r.text
    cur = r.json()
    for side in ("support", "resistance"):
        s = cur[side]
        assert s["strike"] is not None and s["leader_metric"] in ("oi", "volume")
        assert {"code", "score", "label", "token", "icon"} <= set(s["state"])
    assert cur["overall_bias"]["label"] and cur["confusion"]["active"] in (True, False)
    assert cur["support"]["strike"] <= cur["atm"] + 50 * 1 + 1e-9                 # support window ends at ATM+1
    st = client.get("/api/sr/story", params={"symbol": "NIFTY", "expiry": exp}).json()
    assert st["state_path"]["S"] and st["verdict"]
    assert any(e["kind"] == "BASELINE" for e in st["events"])


def test_sr_future_basis_on_demand(client):
    exp = client.get("/api/expiries", params={"symbol": "NIFTY"}).json()[0]
    r = client.get("/api/sr/current", params={"symbol": "NIFTY", "expiry": exp, "basis": "future"})
    assert r.status_code == 200 and r.json()["basis"] == "future"


def test_ws_sr_pushes_once_then_only_on_change(client):
    exp = client.get("/api/expiries", params={"symbol": "NIFTY"}).json()[0]
    key = f"NIFTY|{exp}|spot"
    with client.websocket_connect("/live") as ws:
        ws.send_text(orjson.dumps({"op": "sub", "channel": "sr", "keys": [key]}).decode())
        first = orjson.loads(ws.receive_bytes())
        assert key in first.get("sr", {})
        rec = client.app.state.rec
        sig = rec.sr.ws_payload(key)[0]
        c = next(iter(rec.hub.clients))
        assert c.sent_sr[key] == sig                       # next frames carry no 'sr' unless the signature changes
        assert "sr" not in (rec.hub.frame(c, {}) or {})


def test_restart_recovers_state_from_sr_events(mock_settings):
    from app.core import Recorder
    from app.storage.memory import MemoryStore
    import asyncio

    async def go():
        store = MemoryStore("MOCK")
        e, clk, log = run_blood_bath_day()
        for r in log:
            r["env"], r["expiry"] = "MOCK", DAY
            r["trade_date"] = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 19800))
        await store.insert_sr_events(log)
        rec = Recorder(mock_settings, store=store)
        rec.master.set(rec.mock.master_list())
        eng = await rec.sr.engine("NIFTY", DAY, "spot")
        return eng

    eng = asyncio.run(go())
    assert eng.sides["S"].state == "S_BLOOD_BATH_X" and eng.sides["S"].level == 2 and eng.sides["S"].leader == 23800
