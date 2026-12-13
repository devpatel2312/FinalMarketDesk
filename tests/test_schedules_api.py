"""Schedules (start-now, holidays, window end) and the API in mock mode."""
import time
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from app.schedules import RecorderGate, Schedule, ScheduleStore
from app.settings import IST


def dt(d, h, m):
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


WED = date(2026, 12, 2)


def test_window_and_holiday_rules(tmp_path):
    s = Schedule(None, "nubra_india", "09:15", "15:30")
    assert s.window_contains(dt(WED, 9, 15)) and not s.window_contains(dt(WED, 15, 30))
    assert not s.window_contains(dt(WED, 10, 0), holidays=frozenset({WED}))
    assert not s.window_contains(dt(date(2026, 12, 5), 10, 0))                 # Saturday
    c = Schedule(None, "custom", "22:00", "02:00", list(range(7)), instruments=["NSE:SBIN"])   # overnight window
    assert c.window_contains(dt(WED, 23, 0)) and c.window_contains(dt(WED, 1, 0))
    assert c.window_contains(dt(WED, 10, 0), holidays=frozenset({WED})) is False   # outside window
    with pytest.raises(ValueError):
        Schedule(None, "custom", "09:00", "10:00").validate()


def test_save_inside_window_starts_now_and_end_closes_day(tmp_path):
    store = ScheduleStore(tmp_path / "c.sqlite")
    ended = []
    gate = RecorderGate(store, holidays=frozenset(), on_window_end=lambda s, now: ended.append(s.id))
    sc = store.save(Schedule(None, "nubra_india", "09:15", "15:30"))
    gate.reconcile(dt(WED, 10, 0))
    assert gate.records("nubra", "NSE:NIFTY") and not gate.records("mock", "NSE:SBIN")
    gate.reconcile(dt(WED, 15, 30))
    assert ended == [sc.id] and not gate.records("nubra", "NSE:NIFTY")


def test_custom_group_records_listed_instruments(tmp_path):
    store = ScheduleStore(tmp_path / "c.sqlite")
    gate = RecorderGate(store, holidays=frozenset())
    store.save(Schedule(None, "custom", "00:00", "23:59", list(range(7)), True, ["NSE:SBIN"]))
    gate.reconcile(dt(WED, 12, 0))
    assert gate.records("nubra", "NSE:SBIN") and not gate.records("nubra", "NSE:INFY")


@pytest.fixture
def client(mock_settings):
    from app.main import create_app
    with TestClient(create_app(mock_settings)) as c:
        time.sleep(1.5)
        yield c


def test_api_schedule_start_now(client):
    for s in client.get("/api/schedules").json():
        client.delete(f"/api/schedules/{s['id']}")
    now = datetime.now(IST)
    r = client.post("/api/schedules", json={"group": "custom", "instruments": ["NSE:NIFTY"], "start_time": "00:00",
                                            "end_time": "23:59:59", "days": list(range(7))})
    assert r.status_code == 200 and r.json()["running"] is True
    later = (now.hour + 2) % 24
    r = client.post("/api/schedules", json={"group": "custom", "instruments": ["NSE:SBIN"],
                                            "start_time": f"{later:02d}:00", "end_time": f"{later:02d}:30",
                                            "days": list(range(7))})
    assert r.json()["running"] is False
    assert client.post("/api/schedules", json={"group": "x", "start_time": "1", "end_time": "2"}).status_code == 400


def test_api_core_endpoints(client):
    exp = client.get("/api/expiries", params={"symbol": "NIFTY"}).json()[0]
    ch = client.get("/api/chain/live", params={"symbol": "NIFTY", "expiry": exp}).json()
    assert ch["rows"] and ch["lot_size"] == 75 and ch["atm"] is not None
    leg = next(r for r in ch["rows"] if r["strike"] == ch["atm"])["ce"]
    if leg:
        assert {"prev_close", "day_open", "chg_from_open", "chg_from_prev"} <= set(leg)
    c = client.get("/api/candles", params={"instrument": "NSE:NIFTY", "tf": "1m"}).json()
    assert len(c["t"]) <= 5000 and len(c["t"]) == len(c["c"])
    assert client.get("/api/candles", params={"instrument": "NSE:NIFTY", "tf": "7m"}).status_code == 400
    now = int(time.time() * 1000)
    assert client.get("/api/depth/history", params={"instrument": "NSE:NIFTY", "from": now - 11 * 60_000,
                                                    "to": now}).status_code == 400
    h = client.get("/api/history/chain", params={"symbol": "NIFTY", "expiry": exp, "date": date.today().isoformat(),
                                                 "res": 1, "from": "10:00", "to": "10:20"})
    assert h.status_code == 400                                           # 1 s: max 10 min for all strikes
    h = client.get("/api/history/chain", params={"symbol": "NIFTY", "expiry": exp, "date": date.today().isoformat(),
                                                 "res": 1, "from": "10:00", "to": "10:20", "strikes": 5})
    assert h.status_code == 200 and len(h.json()["contracts"]) <= 22
    st = client.get("/api/stats").json()
    assert st["engine"] == "memory" and st["nubra_limit"] == 10000
    assert client.get("/api/health").json()["env"] == "MOCK"


def test_etag_304(client):
    r = client.get("/api/universe")
    r2 = client.get("/api/universe", headers={"If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304


def test_ws_live_sends_chain_full_then_diff(client):
    import orjson
    exp = client.get("/api/expiries", params={"symbol": "NIFTY"}).json()[0]
    with client.websocket_connect("/live") as ws:
        ws.send_text(orjson.dumps({"op": "sub", "channel": "chain", "keys": [f"NIFTY|{exp}|spot"]}).decode())
        first = orjson.loads(ws.receive_bytes())
        assert "full" in first["chain"][f"NIFTY|{exp}|spot"]
        second = orjson.loads(ws.receive_bytes())
        assert "diff" in second["chain"][f"NIFTY|{exp}|spot"]


def test_api_key_required(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("USE_MOCK", "1")
    monkeypatch.setenv("API_KEY", "s3cret")
    from app import settings
    from app.main import create_app
    with TestClient(create_app(settings.load(env_file=tmp_path / "x.env"))) as c:
        assert c.get("/api/universe").status_code == 401
        assert c.get("/api/health").status_code == 200
        assert c.get("/api/universe", headers={"X-API-Key": "s3cret"}).status_code == 200
        assert c.post("/api/login", json={"key": "nope"}).status_code == 401


def test_public_view_admin_writes(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("USE_MOCK", "1")
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.setenv("ADMIN_KEY", "adm1n")
    from app import settings
    from app.main import create_app
    body = {"group": "custom", "instruments": ["NSE:SBIN"], "start_time": "00:00", "end_time": "23:59", "days": [0]}
    with TestClient(create_app(settings.load(env_file=tmp_path / "x.env"))) as c:
        assert c.get("/api/universe").status_code == 200                       # anyone can view
        assert c.post("/api/schedules", json=body).status_code == 401           # but not change
        assert c.post("/api/login", json={"key": "nope"}).status_code == 401
        assert c.post("/api/login", json={"key": "adm1n"}).json()["admin"] is True
        assert c.post("/api/schedules", json=body).status_code == 200           # cookie now set
