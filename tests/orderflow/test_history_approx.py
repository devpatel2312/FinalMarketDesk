"""The approximate historical footprint on REAL data (tests/fixtures/nubra: captured Nubra 1-second history)."""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from app.orderflow.config import load_settings
from app.orderflow.footprint import APPROX, FootprintStore
from app.orderflow.history_approx import aggregate, from_json, option_flow, series, to_json
from app.orderflow.normalize import nubra as nb

S = load_settings()
DAY = date(2026, 12, 11)


def test_approx_footprint_from_real_1s_history(nubra_fx):
    master = nb.instruments(nubra_fx.load("instruments_NIFTY"))
    idx = series(nubra_fx.load("hist1s_NIFTY_index"))
    it, ip = idx["close"][0], idx["close"][1] / 100
    flows = []
    for sym in ("NIFTY26D1525900CE", "NIFTY26D1525900PE"):
        inst = next(i for i in master.values() if i.symbol == sym)
        ser = series(nubra_fx.load(f"hist1s_{sym}"))
        f = option_flow(inst, ser, it, ip, 0.065)
        tv = ser["tick_volume"][1][1:]
        assert f.qty.sum() <= tv.sum() and f.qty.sum() > 0.9 * tv.sum()   # first point dropped, rest kept
        assert ser["tick_volume"][1][0] not in f.qty or ser["tick_volume"][1][0] < 1e6
        known = (f.direction != 0).mean()
        assert known > 0.8, f"too many unknown aggressors ({known:.0%})"
        assert np.all(np.abs(f.dq) <= f.qty)                               # |delta| <= 1
        flows.append(f)
    st = FootprintStore(S.orderflow.timeframes, 3.0)
    aggregate(st, flows, 5.0, it, ip)
    c1 = st.series("1m")
    assert 15 <= len(c1) <= 25 and all(c.status == APPROX for c in c1)    # a 20-minute window
    vol = sum(c.volume for c in c1)                                           # lots x |delta|
    assert vol == pytest.approx(sum(f.dq.sum() / f.inst.lot_size for f in flows))
    cell = next(x for c in c1 for x in c.cells.values() if x.trades)
    assert cell.contrib and (cell.ce_bull + cell.ce_bear > 0 or cell.pe_bull + cell.pe_bear > 0)
    one = flows[0].inst.expiry.isoformat()                                      # expiry filter keeps that option only
    assert all(v.volume == pytest.approx(c.volume) for c in c1 for v in [c.view([one])])
    with_px = [c for c in c1 if c.close is not None]
    assert len(with_px) >= len(c1) - 1                                       # at most the window-edge bar lacks index ticks
    for c in with_px:
        assert c.low <= c.close <= c.high
        traded = [px for px, x in c.cells.items() if x.total > 0]
        assert all(c.low - 5 <= px <= c.high for px in traded)             # index_at_trade: inside the bar
    back = from_json(to_json(st), S.orderflow.timeframes, 3.0, 0)
    a, b = back.series("5m"), st.series("5m")                               # cache stores cells rounded to 1e-3
    assert [c.ts_ms for c in a] == [c.ts_ms for c in b]
    for x, y in zip(a, b):
        assert x.delta == pytest.approx(y.delta, abs=1e-3 * max(1, len(y.cells)))
        assert x.status == APPROX
