"""
================================================================================
 ALGO: EXPECTED TOP / BOTTOM REVERSAL
================================================================================
 THE IDEA
   The order-flow chart draws two lines: EXPECTED TOP and EXPECTED BOTTOM.
   We expect the market to turn around at these lines. This algo checks, on past
   days, whether it really did.

 THE STEPS (top side; the bottom side is the same, upside down)
   1. WAIT    Price is between the two lines. Do nothing.
   2. NOTE    Price touches the expected top. Write it down, but do not trade yet.
   3. WATCH   Price may go above the line. Remember how high it went.
   4. SOLID   A 1-minute candle closes back BELOW the line. The top is confirmed:
              SELL here. The target is the expected bottom.
   5. RESULT  - Price reaches the expected bottom      -> TARGET
              - A 1-minute candle closes above the highest point of step 3
                                                       -> FAILED (back to step 3)
              - The market closes first                -> DAY END

 WHERE THE LINES COME FROM
   Support / resistance, and how strong the strike next to it is (WTT / WTB).
     points = (weakness % - 40) x (gap between the two strikes x 0.016)
   WTT moves the line up, WTB moves it down. A STRONG level is used as it is.

 GOOD TO KNOW
   - Only information known at that second is used. The algo never looks ahead.
   - A line that jumps over the price is not a touch: the price must move to the line.
   - The first minutes are skipped, because volume starts at zero and the lines jump.
   - Results are points of the index / stock, without brokerage or slippage.

 TO IMPROVE IT LATER
   Change `expected_lines` (where the lines are) or the marked steps in `run`.
   To add another algo: new file, same `run(day, settings)`, add it in __init__.py.
================================================================================
"""
from __future__ import annotations

ID = "reversal"
NAME = "Expected top / bottom reversal"
ABOUT = ("Waits for price to touch the expected top or bottom. If a 1-minute candle then closes back inside the lines, "
         "it trades towards the other line.")
DEFAULTS = {"weakness_base": 40, "skip_minutes": 5, "exit_on_break": True}

PER_POINT = 0.016               # the same number as on the chart (web/src/orderflow/srLines.ts)


# ------------------------------------------------------------------------------
#  WHERE ARE THE LINES?
# ------------------------------------------------------------------------------
def expected_price(level: float, challenger: float, pct: float, base: float) -> float:
    """Support 25,000, WTB 24,900 at 75 %: (75 - 40) x (100 x 0.016) = 56 points down = 24,944."""
    return round(level + max(0.0, pct - base) * (challenger - level) * PER_POINT, 2)


def _line(side: dict | None, base: float) -> float | None:
    if not side or side.get("strike") is None:
        return None
    code = (side.get("state") or {}).get("code") or ""
    if code.endswith("_WTT") and side.get("up_strike") is not None:
        return expected_price(side["strike"], side["up_strike"], side["up_pct"], base)
    if code.endswith("_WTB") and side.get("down_strike") is not None:
        return expected_price(side["strike"], side["down_strike"], side["down_pct"], base)
    return float(side["strike"])


def expected_lines(levels: dict | None, base: float = 40) -> tuple[float, float] | None:
    """(expected top, expected bottom), or None when there is no usable range."""
    if not levels:
        return None
    top, bottom = _line(levels.get("resistance"), base), _line(levels.get("support"), base)
    return (top, bottom) if top is not None and bottom is not None and top > bottom else None


# ------------------------------------------------------------------------------
#  THE ALGO
# ------------------------------------------------------------------------------
def run(day, settings: dict | None = None) -> dict:
    """day: .live (optional: still running), .start (ms), .price (one per second, NaN = none), .levels (S/R, one per .level_step seconds)."""
    cfg = DEFAULTS | (settings or {})
    lines = [expected_lines(x, cfg["weakness_base"]) for x in day.levels]
    ms = lambda s: day.start + s * 1000
    trades: list[dict] = []
    notes: list[dict] = []           # every touch of a line
    note = trade = None              # what we are watching / the open trade
    before = None                    # (price, lines) one second ago
    inside = seen = 0
    nearest = {"top": None, "bottom": None}
    last = None

    def close(s: int, price: float, why: str) -> None:
        nonlocal trade
        trade.update(exit_time=ms(s), exit=price, result=why, points=round((price - trade["entry"]) * trade["dir"], 2))
        trades.append({k: v for k, v in trade.items() if k != "dir"})
        trade = None

    for s, price in enumerate(day.price):
        price = round(float(price), 2)
        if price != price:                                   # no price yet
            continue
        last = (s, price)
        now = lines[min(s // day.level_step, len(lines) - 1)]
        candle_closed = (s + 1) % 60 == 0

        # ---- STEP 5: RESULT of the open trade
        if trade:
            move = (price - trade["entry"]) * trade["dir"]
            trade["best"], trade["worst"] = max(trade["best"], round(move, 2)), min(trade["worst"], round(move, 2))
            if (price - trade["target"]) * trade["dir"] >= 0:
                close(s, price, "TARGET")
                note = None
            elif cfg["exit_on_break"] and candle_closed and (note["extreme"] - price) * trade["dir"] > 0:
                close(s, price, "FAILED")                    # keep the note: it may still come back

        # ---- STEPS 3 and 4: WATCH, then SOLID
        if note and not trade:
            up = note["side"] == "TOP"
            note["extreme"] = max(note["extreme"], price) if up else min(note["extreme"], price)
            note["beyond"] = round(abs(note["extreme"] - note["line"]), 2)
            back = price < note["line"] if up else price > note["line"]
            if candle_closed and back:
                target = None if now is None else now[1] if up else now[0]
                if target is None or (target >= price if up else target <= price):
                    note["outcome"] = "NO ROOM"              # the other line is already behind the price
                    note = None
                else:
                    note["outcome"], note["solid_time"] = "SOLID", note.get("solid_time") or ms(s)
                    trade = {"side": note["side"], "action": "SELL" if up else "BUY", "dir": -1 if up else 1,
                             "touch_time": note["time"], "line": note["line"], "beyond": note["beyond"],
                             "entry_time": ms(s), "entry": price, "target": target, "best": 0.0, "worst": 0.0}

        # ---- STEPS 1 and 2: WAIT between the lines, NOTE a touch
        if not note and not trade and before and before[1] and s >= cfg["skip_minutes"] * 60:
            old, (top, bottom) = before
            if bottom < old < top and (price >= top or price <= bottom):
                up = price >= top
                note = {"side": "TOP" if up else "BOTTOM", "time": ms(s), "line": top if up else bottom, "price": price,
                        "extreme": price, "beyond": 0.0, "outcome": "NO RETURN"}
                notes.append(note)

        # ---- for the report: how close did it come?
        if now and s >= cfg["skip_minutes"] * 60:
            seen += 1
            if now[1] < price < now[0]:
                inside += 1
                for k, gap in (("top", now[0] - price), ("bottom", price - now[1])):
                    nearest[k] = round(gap if nearest[k] is None else min(nearest[k], gap), 2)
        before = (price, now)

    live = getattr(day, "live", False)                       # the session is still running
    if trade:
        close(*last, "OPEN" if live else "DAY END")
    elif note and live:
        note["outcome"] = "WATCHING"
    return {"trades": trades, "notes": notes, "summary": summary(trades),
            "between_pct": round(100 * inside / seen) if seen else 0, "nearest": nearest}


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
            "target": count("TARGET"), "failed": count("FAILED"), "day_end": count("DAY END")}
