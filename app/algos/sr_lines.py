"""
================================================================================
 ALGO: EVENTS + SUPPORT / RESISTANCE LINES
================================================================================
 THE ORDER OF CHECKS (every second)
   1. EVENTS     What do the support and the resistance event say (the same events as in
                 the option chain's list)?
                   check = "both"  both must be bullish for a BUY, both bearish for a SELL.
                                   One against the other: no trade.
                   check = "side"  a BUY looks at the support event only,
                                   a SELL looks at the resistance event only.
   2. SUP / RES  Price comes down to the support     -> BUY,  target the resistance
                 Price comes up to the resistance    -> SELL, target the support
   3. WTT / WTB  Price comes down to the support's WTT strike      -> BUY,  target the resistance
                 Price comes up to the resistance's WTB strike     -> SELL, target the support
   4. EXPECTED   Price comes down to the expected bottom -> BUY,  target the expected top
                 Price comes up to the expected top      -> SELL, target the expected bottom

 EVERY TRADE
   - Needs space: the target line must be further than `min_space` points from the touched line and
     from the price. Support and resistance on the same strike: no trade.
   - target_points / stop_points: your own distances from the entry. 0 = the target line / no stop.
   - Ends at the target, at the stop, when the event of its own side turns against it
     (exit_on_opposite), or with the session. The target and the stop do not move.
   - One trade at a time. A line can be used again after a 1-minute candle has closed back on
     the side the price came from.

 GOOD TO KNOW
   - Only what was known at that second is used. A line that jumps over the price is no touch.
   - A shift counts once it is in the events list (30 s), not while the card says "settling".
   - Results are points of the index / stock, without brokerage or slippage.

 TO ADD ANOTHER ALGO: new file with the same names, add it in __init__.py.
================================================================================
"""
from __future__ import annotations

from ..sr_events import RISES, direction, state_for

ID = "sr_lines"
NAME = "Events + support / resistance lines"
ABOUT = ("Checks the support and resistance events first. Bullish: buys when price comes down to a support line, towards resistance. "
         "Bearish: sells when price comes up to a resistance line, towards support.")
DEFAULTS = {"check": "both", "from_level": True, "from_weak": True, "from_expected": True, "target_points": 0, "stop_points": 0,
            "min_space": 0, "exit_on_opposite": True, "skip_minutes": 5, "weakness_base": 40, "rise": 5}
CHOICES = {"check": ("both", "side")}

PER_POINT = 0.016               # the same number as on the chart (web/src/orderflow/srLines.ts)
BUY, SELL = 1, -1


# ------------------------------------------------------------------------------
#  THE EVENTS AND THE LINES
# ------------------------------------------------------------------------------
def expected_price(level: float, challenger: float, pct: float, base: float) -> float:
    """Support 25,000, WTB 24,900 at 75 %: (75 - 40) x (100 x 0.016) = 56 points down = 24,944."""
    return round(level + max(0.0, pct - base) * (challenger - level) * PER_POINT, 2)


def read(levels: dict | None, cfg: dict) -> dict | None:
    """Both sides' event, direction (+1 bullish, -1 bearish, 0 not settled) and lines; None while a side is missing."""
    out = {}
    for name, code in (("support", "S"), ("resistance", "R")):
        side = (levels or {}).get(name)
        now = state_for(side, cfg["rise"]) if side else None
        if now is None:
            return None
        weak = now["challenger"] if now["state"] in ("WTT", "WTB") else None
        level = float(side["strike"])
        out[code] = {"event": {"state": now["state"], "origin": now["origin"]},
                     "dir": 0 if now["moving"] else direction(code, now["state"], now["origin"]),
                     "LEVEL": level, "WEAK": weak, "weak": now["state"],
                     "EXPECTED": level if weak is None else expected_price(level, weak, now["pct"] or 0, cfg["weakness_base"])}
    return out


def entry_lines(now: dict, cfg: dict) -> list[tuple[int, str, float, float]]:
    """(BUY / SELL, kind, line, target line) in the order in which they are checked."""
    s, r, out = now["S"], now["R"], []
    if cfg["from_level"]:
        out += [(BUY, "LEVEL", s["LEVEL"], r["LEVEL"]), (SELL, "LEVEL", r["LEVEL"], s["LEVEL"])]
    if cfg["from_weak"]:
        if s["weak"] == "WTT":
            out.append((BUY, "WEAK", s["WEAK"], r["LEVEL"]))
        if r["weak"] == "WTB":
            out.append((SELL, "WEAK", r["WEAK"], s["LEVEL"]))
    if cfg["from_expected"]:
        out += [(BUY, "EXPECTED", s["EXPECTED"], r["EXPECTED"]), (SELL, "EXPECTED", r["EXPECTED"], s["EXPECTED"])]
    return out


def allowed(now: dict, way: int, check: str) -> bool:
    own, other = (now["S"], now["R"]) if way == BUY else (now["R"], now["S"])
    return own["dir"] == way and (check == "side" or other["dir"] == way)


# ------------------------------------------------------------------------------
#  THE ALGO
# ------------------------------------------------------------------------------
def run(day, settings: dict | None = None) -> dict:
    """day: .live (optional: still running), .start (ms), .price (one per second, NaN = none), .levels (S/R, one per .level_step seconds)."""
    cfg = DEFAULTS | (settings or {})
    cfg["rise"] = min(RISES[-1], max(RISES[0], int(cfg["rise"])))
    ms = lambda s: day.start + s * 1000
    trades: list[dict] = []
    notes: list[dict] = []           # touches that were not traded, and why
    trade = last = before = None     # the open trade / (second, price) / (price, lines) one second ago
    used: set = set()                # lines that wait for a candle to close on the other side again
    now, at = None, -1

    def close(s: int, price: float, why: str) -> None:
        nonlocal trade
        way = trade.pop("way")
        trade.update(exit_time=ms(s), exit=price, result=why, points=round((price - trade["entry"]) * way, 2))
        trades.append(trade)
        trade = None

    for s, price in enumerate(day.price):
        price = round(float(price), 2)
        if price != price:                                   # no price yet
            continue
        last = (s, price)
        i = min(s // day.level_step, len(day.levels) - 1)
        if i != at:
            at, now = i, read(day.levels[i], cfg)
            lines = entry_lines(now, cfg) if now else []

        # ---- THE OPEN TRADE
        if trade:
            way = trade["way"]
            move = round((price - trade["entry"]) * way, 2)
            trade["best"], trade["worst"] = max(trade["best"], move), min(trade["worst"], move)
            if (price - trade["target"]) * way >= 0:
                close(s, price, "TARGET")
            elif trade["stop"] is not None and (price - trade["stop"]) * way <= 0:
                close(s, price, "STOP")
            elif cfg["exit_on_opposite"] and now and now["S" if way == BUY else "R"]["dir"] == -way:
                close(s, price, "EVENT")

        # ---- A LINE IS TOUCHED: the price moved to where the line was a second ago
        elif before and now and s >= cfg["skip_minutes"] * 60:
            was, old = before
            hit = [x for x in old if (x[0], x[1]) not in used and (was - x[2]) * x[0] > 0 >= (price - x[2]) * x[0]]
            why = None
            for way, kind, line, goal in hit:
                used.add((way, kind))
                if trade:
                    continue
                facts = {"action": "BUY" if way == BUY else "SELL", "kind": kind, "line": line,
                         "support": now["S"]["event"], "resistance": now["R"]["event"]}
                if not allowed(now, way, cfg["check"]):
                    why = why or {**facts, "time": ms(s), "reason": "EVENTS"}
                elif min((goal - line) * way, (goal - price) * way) <= cfg["min_space"]:
                    why = why or {**facts, "time": ms(s), "reason": "NO SPACE"}
                else:
                    trade = {**facts, "way": way, "entry_time": ms(s), "entry": price, "best": 0.0, "worst": 0.0,
                             "target": round(price + way * cfg["target_points"], 2) if cfg["target_points"] else goal,
                             "stop": round(price - way * cfg["stop_points"], 2) if cfg["stop_points"] else None}
            if why and not trade:
                notes.append(why)

        if (s + 1) % 60 == 0 and used:                       # a candle closed: which lines can be touched again?
            used -= {(way, kind) for way, kind, line, _ in lines if (price - line) * way > 0}
        before = (price, lines)

    if trade:
        close(*last, "OPEN" if getattr(day, "live", False) else "DAY END")
    return {"trades": trades, "notes": notes, "summary": summary(trades), "now": None if now is None else
            {"buy": allowed(now, BUY, cfg["check"]), "sell": allowed(now, SELL, cfg["check"])}}


# ------------------------------------------------------------------------------
#  THE REPORT
# ------------------------------------------------------------------------------
def summary(trades: list[dict]) -> dict:
    points = [t["points"] for t in trades]
    wins = [p for p in points if p > 0]
    count = lambda why: sum(t["result"] == why for t in trades)
    return {"trades": len(trades), "wins": len(wins), "losses": sum(p < 0 for p in points),
            "win_pct": round(100 * len(wins) / len(trades)) if trades else None,
            "points": round(sum(points), 2), "average": round(sum(points) / len(points), 2) if points else None,
            "target": count("TARGET"), "stop": count("STOP"), "event": count("EVENT"), "day_end": count("DAY END")}
