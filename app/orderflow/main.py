"""CLI entry:  python -m app.orderflow --source nubra|binance|replay [--underlying NIFTY ...] [--seconds 30]

Starts the source, runs the smart expiry selector for each underlying, watches the selected expiries
and prints what arrives (event counts, market state, snapshot time, expiry scores). The pricing /
order-flow pipeline and the server are added by later prompts (4-6); replay arrives in Prompt 6.

  --check     validate config/settings.yaml + config/events.yaml and exit
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import logging
import sys
import time
from collections import Counter
from datetime import date, datetime, timezone

from .config import Settings, load_events, load_settings
from .expiry_selector import ExpirySelector, ExpiryService, Selection
from .flow import FlowRouter

log = logging.getLogger("orderflow")

# name -> "module:Class". Never a mock source.
SOURCES: dict[str, str] = {
    "nubra": "app.orderflow.sources.nubra:NubraSource",
    "binance": "app.orderflow.sources.binance:BinanceSource",
}
DEFAULT_UNDERLYINGS = {"nubra": ["NIFTY"], "binance": ["BTC"]}


def _parse(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="python -m app.orderflow", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=["nubra", "binance", "all", "replay"], default="nubra")
    ap.add_argument("--market", choices=["india", "crypto"], default="india", help="replay: which recording")
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed (0 = max)")
    ap.add_argument("--serve", action="store_true", help="run the order-flow API/WebSocket server")
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--date", type=date.fromisoformat, help="replay date (YYYY-MM-DD), required with --source replay")
    ap.add_argument("--underlying", nargs="*", help="underlyings to watch (default NIFTY / BTC)")
    ap.add_argument("--seconds", type=float, default=30, help="how long to stream before exiting (0 = forever)")
    ap.add_argument("--check", action="store_true", help="validate config and exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    if a.source == "replay" and not a.date:
        ap.error("--source replay needs --date YYYY-MM-DD")
    return a


def make_source(name: str, settings: Settings):
    mod, cls = SOURCES[name].split(":")
    return getattr(importlib.import_module(mod), cls)(settings)


def _fmt_ms(ms: int | None) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z") if ms else "-"


def print_selection(sel: Selection) -> None:
    print(f"\n{sel.underlying}: selected {[e.isoformat() for e in sel.selected]}  (nearest {sel.nearest}, monthly {sel.monthly})")
    print(f"  {'expiry':<11} {'score':>6} {'vol%':>6} {'oi%':>6} {'dOI%':>6} {'evt':>4}  reasons / events")
    for s in sel.scores:
        mark = "*" if s.selected else " "
        print(f" {mark}{s.expiry.isoformat():<11} {s.score:6.3f} {s.vol_share * 100:6.1f} {s.oi_share * 100:6.1f} "
              f"{s.doi_share * 100:6.1f} {s.event_bonus:4.1f}  {','.join(s.reasons)} {'; '.join(s.events)}")


def print_flow(f, detail: bool = False) -> None:
    st = f.top_stats()
    fwd = ", ".join(f"{e}: {v['F']:,.2f} ({v['method']})" for e, v in st["forwards"].items())
    print(f"  {f.u}: spot={st['spot']} bucket={st['bucket']} support={st['support_dq']:,.1f} "
          f"resistance={st['resistance_dq']:,.1f} net_delta={st['session_net_delta']:+,.2f} diag={st['diag']}")
    if not detail:
        return
    print(f"    forwards: {fwd}")
    view = f.ladder_view()
    spot = st["spot"] or 0
    near = sorted(view.values(), key=lambda r: abs(r.price - spot))[:12]
    print(f"    ladder near spot ({len(view)} buckets):  price   resistance   support   orders(res/sup)")
    for r in sorted(near, key=lambda r: -r.price):
        print(f"      {r.price:>12,.2f} {r.res_dq:12,.1f} {r.sup_dq:9,.1f}   {r.res_orders:.0f}/{r.sup_orders:.0f}")
    fps = f.fp.series("1m")
    print(f"    footprint: {len(fps)} captured 1m candles")
    for c in fps[-3:]:
        print(f"      {datetime.fromtimestamp(c.ts_ms / 1000).strftime('%H:%M')} O={c.open} C={c.close} vol={c.volume:,.2f} "
              f"delta={c.delta:+,.2f} poc={c.poc} cells={len(c.cells)}")


async def run(a: argparse.Namespace, s: Settings) -> int:
    src = make_source(a.source, s)
    await src.start()
    events = load_events().events
    sel = ExpirySelector(s.expiry_selection.weights, s.expiry_selection.max_expiries, events,
                         tuple(s.expiry_selection.always_include), s.expiry_selection.event_min_oi_share)

    router = FlowRouter(s, src.market, src.store)

    async def on_change(selection: Selection) -> None:
        print_selection(selection)
        router.flow(selection.underlying).set_expiries(selection.selected)
        await src.watch(selection.underlying, selection.selected)

    svc = ExpiryService(sel, src.market, src.expiry_stats, src.bounds, on_change, s.expiry_selection.recompute_minutes * 60,
                        segment_fn=lambda u: str(src.store.info(u).segment) if u in src.store else None)
    unds = [u.upper() for u in (a.underlying or DEFAULT_UNDERLYINGS[a.source])]
    for u in unds:
        if u not in src.store:
            log.error("%s has no options on %s", u, a.source)
            continue
        await svc.add(u)
    svc.start()
    counts: Counter = Counter()
    t0 = time.time()
    last_print = t0

    async def consume():
        nonlocal last_print
        async for ev in src.events():
            kind = type(ev).__name__
            if kind == "OptionQuote":
                kind += f"[{ev.source}]"
            counts[kind] += 1
            router.advance(int(time.time() * 1000))
            router.on_event(ev)
            if time.time() - last_print >= 10:
                last_print = time.time()
                st = src.status()
                print(f"[{time.time() - t0:5.0f}s] {st.state} connected={st.connected} subs={st.subscriptions} "
                      f"events={dict(counts)} dropped={getattr(src, 'dropped', 0)}")
                for u, f in router.flows.items():
                    print_flow(f)
    try:
        if a.seconds > 0:
            await asyncio.wait_for(consume(), a.seconds)
        else:
            await consume()
    except asyncio.TimeoutError:
        pass
    for f in router.flows.values():
        f.recompute(force=True)
        print_flow(f, detail=True)
    st = src.status()
    print(f"\nsummary after {time.time() - t0:.0f}s: state={st.state} snapshot={_fmt_ms(st.snapshot_ts_ms)} "
          f"subscriptions={st.subscriptions} events={dict(counts)} dropped={getattr(src, 'dropped', 0)}")
    for u in unds:
        if u in src.store:
            print(f"  {u}: {src.market_state(u)}")
    if st.errors:
        print("  recent errors:", st.errors[-3:])
    await svc.stop()
    await src.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    a = _parse(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    s = load_settings()
    ev = load_events()
    log.info("config ok: max_expiries=%d, mapping=%s, models=%s; %d events (%d to verify)",
             s.expiry_selection.max_expiries, s.orderflow.mapping_mode, dict(s.pricing.model),
             len(ev.events), sum(e.verify for e in ev.events))
    if a.check:
        return 0
    if a.serve:
        return serve(a, s)
    if a.source not in SOURCES:
        log.error("streaming to the console needs --source nubra|binance; use --serve for 'all' and 'replay'")
        return 2
    return asyncio.run(run(a, s))


def serve(a: argparse.Namespace, s: Settings) -> int:
    """Standalone server (the Market Desk app mounts the same router at /api/orderflow)."""
    from contextlib import asynccontextmanager

    import uvicorn
    from fastapi import FastAPI

    from app import settings as app_settings_mod

    from .api import make_router
    from .service import OrderFlowService

    app_s = app_settings_mod.load()
    markets = {"nubra": ("india",), "binance": ("crypto",), "all": ("india", "crypto"), "replay": ()}[a.source]
    svc = OrderFlowService(s, app_settings=app_s, rec=None, markets=markets)

    @asynccontextmanager
    async def lifespan(app):
        await svc.start()
        if a.source == "replay":
            await svc.start_replay(a.market, a.date, a.speed)
        yield
        await svc.stop()

    app = FastAPI(title="Options Order-Flow Chart", lifespan=lifespan)
    app.include_router(make_router(svc))
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="info", ws="websockets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
