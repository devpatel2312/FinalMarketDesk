"""S/R Story builder, API endpoints, WS 'sr' channel and restart recovery (mock mode)."""
import time
import types

import orjson
import pytest
from fastapi.testclient import TestClient

from app.sr_engine import SRConfig, SREngine
from app.sr_story import build_story, verdict
from tests.test_sr_engine import DAY, PRICE, STRIKES, Clock, chain, step


def run_shift_down_day():
    e = SREngine("NIFTY", DAY, "spot", "TEST", SRConfig(min_hold_s=0))
    e.set_step(STRIKES)
    clk = Clock()
    log = []
    log += step(e, clk, {23900: (1000, 1000), 23800: (820, 820)}, {24200: (1000, 1000)})                # WTB
    log += step(e, clk, {23900: (1000, 1000), 23800: (1100, 1100)}, {24200: (1000, 1000)}, secs=600)    # shift down
    log += step(e, clk, {23900: (500, 500), 23800: (1100, 1100), 23700: (900, 900)}, {24200: (1000, 1000)}, secs=900)
    return e, clk, log


def test_story_path_counters_and_verdict():
    e, clk, log = run_shift_down_day()
    st = build_story(log, [], clk.t, e._step)
    path = [p["state"] for p in st["state_path"]["S"]]
    assert path == ["S_WTB", "S_SHIFT_DOWN", "S_SHIFT_DOWN_WTB"]
    assert st["counters"]["shifts_down"]["S"] == 1 and st["counters"]["shifts_up"]["S"] == 0
    assert sum(st["counters"]["time_in_state"].values()) > 0
    v = st["verdict"]
    assert "moved down 2 strikes to 23,800" in v and "(top to bottom)" in v
    assert "WTB again" in v and "23,700" in v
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
        assert s["strike"] is not None and s["leader_metric"] in ("oi", "volume", "oi+vol") and s["label"] in ("OI", "VOL", "OI+VOL")
        assert {"code", "score", "label"} <= set(s["state"])
    assert cur["overall_bias"]["label"] and cur["confusion"]["active"] in (True, False)
    assert cur["support"]["strike"] <= cur["atm"] + 50 * 1 + 1e-9                 # support window ends at ATM+1
    st = client.get("/api/sr/story", params={"symbol": "NIFTY", "expiry": exp}).json()
    assert st["state_path"]["S"] and st["verdict"]
    assert any(e["kind"] == "BASELINE" for e in st["events"])


def test_scenario_player_endpoint(client):
    r = client.get("/api/sr/scenario")
    assert r.status_code == 200
    j = r.json()
    assert j["scenario"]["steps"] == 8 and j["support"]["state"]["code"].startswith("S_")
    assert client.post("/api/sr/scenario/restart").json() == {"ok": True}


def test_sr_future_basis_on_demand(client):
    exp = client.get("/api/expiries", params={"symbol": "NIFTY"}).json()[0]
    r = client.get("/api/sr/current", params={"symbol": "NIFTY", "expiry": exp, "basis": "future"})
    assert r.status_code == 200 and r.json()["basis"] == "future"


def test_ws_sr_first_push_over_real_socket(client):
    exp = client.get("/api/expiries", params={"symbol": "NIFTY"}).json()[0]
    key = f"NIFTY|{exp}|spot"
    with client.websocket_connect("/live") as ws:
        ws.send_text(orjson.dumps({"op": "sub", "channel": "sr", "keys": [key]}).decode())
        first = orjson.loads(ws.receive_bytes())
        assert key in first.get("sr", {}) and first["sr"][key]["support"]["label"] in ("OI", "VOL", "OI+VOL")


def test_ws_sr_pushes_only_when_signature_changes():
    # deterministic: a fixed provider instead of the moving mock market
    from app.hub import Hub
    state = {"sig": 1}
    hub = Hub(live=types.SimpleNamespace(snapshot=lambda i: None, dirty_candle=set(), dirty_depth=set()),
              chain_builder=None, sr_payload=lambda k: (state["sig"], {"key": k, "sig": state["sig"]}))
    c = hub.add()
    hub.handle(c, {"op": "sub", "channel": "sr", "keys": ["NIFTY|2026-12-01|spot"]})
    assert hub.frame(c, {})["sr"]["NIFTY|2026-12-01|spot"]["sig"] == 1     # first frame pushes
    assert hub.frame(c, {}) is None                                         # unchanged -> nothing sent
    state["sig"] = 2
    assert hub.frame(c, {})["sr"]["NIFTY|2026-12-01|spot"]["sig"] == 2     # changed -> pushed again


def test_restart_recovers_state_from_sr_events(mock_settings):
    from app.core import Recorder
    from app.storage.memory import MemoryStore
    import asyncio

    async def go():
        store = MemoryStore("MOCK")
        e, clk, log = run_shift_down_day()
        for r in log:
            r["env"], r["expiry"] = "MOCK", DAY
            r["trade_date"] = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 19800))
        await store.insert_sr_events(log)
        rec = Recorder(mock_settings, store=store)
        rec.master.set(rec.mock.master_list())
        eng = await rec.sr.engine("NIFTY", DAY, "spot")
        return eng

    eng = asyncio.run(go())
    assert eng.sides["S"].state == "S_SHIFT_DOWN_WTB" and eng.sides["S"].leader == 23800


def test_early_request_before_instruments_does_not_kill_sr(client):
    """Startup race: the app serves crypto before Nubra's instruments load. A NIFTY S/R request in that
    window must answer 'waiting' and must NOT leave a dead engine / cached empty option list - once the
    instruments arrive, NIFTY gets support and resistance like every other index."""
    rec = client.app.state.rec
    full = list(rec.master.items.values())
    exp = client.get("/api/expiries?symbol=NIFTY").json()[0]
    for _ in range(40):                      # let the mock feed fill the live state first
        if client.get(f"/api/sr/current?symbol=BANKNIFTY&expiry={client.get('/api/expiries?symbol=BANKNIFTY').json()[0]}").status_code == 200:
            break
        time.sleep(0.25)
    rec.sr.engines.clear()
    rec.master.set([i for i in full if i.exchange == "BINANCE"])            # Nubra not loaded yet
    assert client.get(f"/api/sr/current?symbol=NIFTY&expiry={exp}").status_code == 503
    assert not any(k.startswith("NIFTY|") for k in rec.sr.engines)          # no dead engine created
    rec.master.set(full)                                                    # Nubra instruments arrive
    r = client.get(f"/api/sr/current?symbol=NIFTY&expiry={exp}")
    assert r.status_code == 200, r.text
    assert r.json()["resistance"]["strike"] and r.json()["support"]["strike"]
