"""
================================================================================
 ALGO: EVENTS + LAST EXPIRY LINES
================================================================================
 THE ORDER OF CHECKS (every second, between from_time and to_time)
   1. EVENTS   What do the support and the resistance event say (the same events as in the option
               chain's list)? You choose which events are bullish and which are bearish; an event
               in neither list is not used. With use_new such an event still counts, by its own signal,
               during the first new_minutes after it was created; with use_old from old_minutes after it was created on.
               The age of an event that was there at the open counts from the open.
                 check = "both"  a BUY with both events in the bullish list, a SELL with both in the bearish list. The own
                                 side (BUY: support, SELL: resistance) must always agree. When the other one does not, it must
                                 be one of the friendly events and (see giving_way()), for a SELL against a bullish support:
                                   losing control     Strong, shifted: a lower strike gains, no higher one. WTT: the WTT % is falling.
                                   stable (use_stable) for trend_minutes: the event is at least so old, no higher strike gains and
                                                      the lower one does not fade; WTT: the WTT % is not rising.
                                 An event of the `decreasing` list instead only while the % that would move it against the trade
                                 falls: the strongest strike above the support, or the WTT %. With or_stable
                                 also when that % is the same as stable_minutes ago, the level did not move since and it does not rise.
                                 A BUY against a bearish resistance is the mirror image (WTB, higher <-> lower).
                                 "gains": the % of the strongest strike there is higher than trend_minutes ago (than when the
                                 level moved, if that is later).
                 check = "side"  a BUY looks at the support event only, a SELL at the resistance event only.
                 check = "guard" like "side", but never a BUY while either side has shifted from the top (2x Bearish, Blood
                                 Bath, 2x Blood Bath) and never a SELL while either side has shifted from the
                                 bottom (2x Bullish, Bull Run, 2x Bull Run). A shift blocks from its first second.
               The events come from the support strike (highest PE OI / volume from `across` strikes above the price
               downward) and the resistance strike (highest CE OI / volume from `across` strikes below the price upward).
               With use_trend a touch is also not traded while the % of a WTT / WTB strike is higher than trend_minutes ago
               (RISING; stable or falling is fine):
                 no BUY   while the support or the resistance is trying to move to the bottom (WTB and rising).
                 no SELL  while the support or the resistance is trying to move to the top (WTT and rising).
               With oi_shift ("oi", "change" = OI added since the open, "both" = each must allow it) the average strike of the
               CE OI and of the PE OI now is compared with shift_minutes ago, see preferred():
                 CE up (away from the price) -> BUY only, CE down (to the price) -> SELL only.
                 CE and PE both up -> BUY only, both down -> SELL only, both to the price (CE down, PE up) -> both.
                 CE stable: PE up -> BUY only, PE down -> SELL only. Both stable -> both.
               For the whole day (the other side is the support for a SELL, the resistance for a BUY):
                 never_today  no more trades of this direction once one of these events was in the list of the other side today.
                 use_day      no more SELL once the support was bullish for day_minutes in total today, no more BUY once the
                              resistance was bearish for so long.
               With use_game (off at first) the game of percentage (accuracy.py) must allow it too: the % of the strongest
               strike above and below the support and the resistance, compared with trend_minutes ago, and what a shift left:
                 no BUY   while a strike below either level is rising, or support shifted down and the old support's % keeps falling,
                          or today support shifted down and then turned WTB below the new support. game_stop says until when:
                          "day" the rest of the day, "falls" until that WTB % falls, "strong" (at first) until support is Strong
                          again, "third" only from the 3rd time it happens that day.
                 no SELL  the mirror image (a strike above rising; resistance shifted up; resistance turned WTT above the new one).
   2. LINES    The 18 lines around the last expiry's closing price: each is further out than the one before
               by 30, 60, 90, 120, 180, 270, 300, 360, 450 (30, 90, 180 ... 1860 from the close). A line below the price is a
               support, a line above it a resistance:
                 Price comes down to a line -> BUY,  target the next line above
                 Price comes up to a line   -> SELL, target the next line below
               `lines` says which lines are traded, one or more of LINES (at first only "expiry", those above):
                 level      the support and the resistance strike of the option chain
                 weak       their WTT / WTB strikes
                 expected   expected bottom / top, see expected(); a strong level is used as it is
                 average    the average of the three; a strong level is used as it is
               The support's lines are for a BUY, the resistance's for a SELL. They move with the events. The target is the next chosen
               line in the direction of the trade: an expiry line or one of the other side, at least GOAL_GAP away.
   3. STRIKES  Only with use_chain (on at first): the option chain's support and resistance strikes must fit too.
                 BUY   only below a limit from the resistance, SELL only above one from the support, see limit():
                   resistance WTT, its % rising    the average of resistance, WTT strike and expected top
                   resistance WTB, its % rising    the lowest of WTB strike and expected top
                   any other                       the resistance strike
                 The support is the mirror image (WTT <-> WTB, highest, expected bottom).

 EVERY TRADE
   - exit_on: "option" (at first): target_points / stop_points are points of the option bought, from the price paid; the trade
     ends when the option's bid reaches them. "index": they are points of the index from the entry. Without option prices (no
     desk) they are always the index's.
   - target_points / stop_points: your own distances from the entry. 0 = the next line (of the index) / no stop.
     The outermost line has no next line: it is traded only with your own target points.
   - stop_pct: the stop as a part of the distance to the target (50 = half of it) instead of stop_points. 0 = stop_points.
   - trail_from / trail_gap / safety_pct (on the option bought; trail_from 0 = off): once the option's bid is trail_from % above
     the price paid, the stop moves to the price paid, then stays trail_gap % points below the best bid % ("TRAIL"). safety_pct:
     the option's stop below the price paid in % ("STOP"), 0 = none. With trail_from the index's next line is no target: winners run.
   - min_target: traded only when the target is at least so many points away from the entry. 0 = every target.
   - Ends at the target, at the stop or with the session; with exit_on_event also when the event of
     its own side (BUY: support, SELL: resistance) is one of the other list. to_time only stops new trades.
   - turn_wait: minutes a losing trade waits after its event has turned. It leaves as soon as the price is back at the entry,
     at the latest when the minutes are over. If the event turns back meanwhile, the trade goes on. 0 = leave at once.
   - One trade at a time. A line can be used again after a 1-minute candle has closed back on the
     side the price came from.

 GOOD TO KNOW
   - Only what was known at that second is used.
   - A line is touched only when the price is still close to it (TOO_FAR). When the price jumps over a line within a second,
     nobody could have traded there.
   - A shift counts once it is in the events list (30 s), not while the card says "settling".
   - Results are points of the index / stock, without brokerage or slippage.
   - A touch that was not traded is followed as if it had been (index points, the same target, no stop): "best" / "worst"
     points while it ran, and "would": TARGET (with its points) or how it stood at the day's end. So a rule can be judged by
     whether it stops good trades or bad ones.

 TO ADD ANOTHER ALGO: new file with the same names (ID, NAME, ABOUT, DEFAULTS, clean, Run, summary), add it
 in __init__.py.
================================================================================
"""
from __future__ import annotations

import re
from datetime import datetime
from itertools import accumulate

from ..algo_options import Desk, summary as option_summary
from ..settings import IST
from ..sr_events import RISES, direction, state_for
from .accuracy import STOP_MODES, Memory, pressure

ID = "expiry_lines"
NAME = "Events + last expiry lines"
ABOUT = ("When the support and resistance events are bullish it waits for price to come down to one of the chosen lines and buys. "
         "When they are bearish it waits for price to come up to a line and sells. When only the other side disagrees, it must be stable or losing control.")

# every event as "S_WTT", "R_TOP_STRONG", ...: side, where the level came from, state
EVENTS = {f"{side}_{origin + '_' if origin else ''}{state}": direction(side, state, origin)
          for side in "SR" for origin in (None, "TOP", "BOTTOM") for state in ("SHIFT", "STRONG", "WTT", "WTB") if origin or state != "SHIFT"}
# against these a trade is possible while they lose control or are stable (check = "both")
FRIENDLY = ("S_STRONG", "S_WTT", "S_BOTTOM_SHIFT", "S_BOTTOM_STRONG", "R_STRONG", "R_WTB", "R_TOP_SHIFT", "R_TOP_STRONG")
# Bull Run and 2x Bull Run of the support end the sells of the day, Blood Bath and 2x Blood Bath of the resistance the buys
RUNS = ("S_BOTTOM_STRONG", "S_BOTTOM_WTT", "R_TOP_STRONG", "R_TOP_WTB")
# against these only while the % that pulls the level against the trade is falling: all that are not one of the RUNS
DECREASING = ("S_STRONG", "S_WTT", "S_BOTTOM_SHIFT", "S_TOP_WTT", "R_STRONG", "R_WTB", "R_TOP_SHIFT", "R_BOTTOM_WTB")
DEFAULTS = {"check": "both", "bullish": [k for k, d in EVENTS.items() if d > 0], "bearish": [k for k, d in EVENTS.items() if d < 0],
            "from_time": "09:20", "to_time": "15:15", "use_new": False, "new_minutes": 5, "use_old": False, "old_minutes": 30, "target_points": 0, "stop_points": 0, "stop_pct": 0, "min_target": 0, "exit_on": "option", "option_min": 5, "option_max": 0, "trail_from": 0, "trail_gap": 10, "safety_pct": 0, "lines": ["expiry"], "use_chain": True, "use_game": False, "game_stop": "strong", "weakness": 40, "use_trend": True, "trend_minutes": 30, "oi_shift": "off", "shift_minutes": 30, "use_day": False, "day_minutes": 30, "never_today": [*RUNS], "friendly": [*FRIENDLY], "decreasing": [*DECREASING], "or_stable": True, "stable_minutes": 60, "use_stable": True,
            "exit_on_event": True, "turn_wait": 0, "rise": 5,
            "across": 1}                    # strikes past the price where support / resistance may be; 1 = as in the option chain

EXPIRY_GAPS = (30, 60, 90, 120, 180, 270, 300, 360, 450)      # from line to line, the first from the close; the same as on the chart
EXPIRY_STEPS = tuple(accumulate(EXPIRY_GAPS))                 # (web/src/orderflow/srLines.ts): 30, 90, 180, 300, 480, 750, 1050, 1410, 1860
BUY, SELL = 1, -1
LINES = ("expiry", "level", "weak", "expected", "average")
GOAL_GAP = 0.001                              # of the price: a line of the option chain that is nearer is no target (NIFTY 26 points)
OI_SHIFT = {"off": (), "oi": ("oi",), "change": ("change",), "both": ("oi", "change")}
RISING = {BUY: "WTB", SELL: "WTT"}             # not traded while the % of this state rises, on either side
TOO_FAR = {True: 0.00025, False: 0.001}       # of the price. Index: 21 points of SENSEX, 6 of NIFTY; others move in bigger steps


def clean(given: dict) -> dict:
    """Checked settings; ValueError says what is wrong. Unknown names are ignored."""
    cfg = DEFAULTS | {k: v for k, v in (given or {}).items() if k in DEFAULTS}
    if cfg["check"] not in ("both", "side", "guard"):
        raise ValueError("check must be both, side or guard")
    if cfg["option_max"] and cfg["option_max"] < cfg["option_min"]:
        raise ValueError("the highest option price must be above the lowest")
    if cfg["game_stop"] not in STOP_MODES:
        raise ValueError(f"game_stop must be one of {list(STOP_MODES)}")
    if cfg["exit_on"] not in ("option", "index"):
        raise ValueError("exit_on must be option or index")
    if cfg["oi_shift"] not in OI_SHIFT:
        raise ValueError(f"oi_shift must be one of {list(OI_SHIFT)}")
    for k in ("bullish", "bearish", "never_today", "friendly", "decreasing"):
        if not isinstance(cfg[k], list) or not all(isinstance(x, str) and x in EVENTS for x in cfg[k]):
            raise ValueError(f"{k}: unknown event")
    if set(cfg["bullish"]) & set(cfg["bearish"]):
        raise ValueError("an event cannot be bullish and bearish")
    if not isinstance(cfg["lines"], list) or not cfg["lines"] or not all(isinstance(x, str) and x in LINES for x in cfg["lines"]):
        raise ValueError(f"lines: choose one or more of {list(LINES)}")
    for k in ("from_time", "to_time"):
        if not isinstance(cfg[k], str) or not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", cfg[k]):
            raise ValueError(f"{k} must be HH:MM")
    if cfg["from_time"] >= cfg["to_time"]:
        raise ValueError("the start time must be before the end time")
    for k, low, high in (("target_points", 0, 100_000), ("stop_points", 0, 100_000), ("stop_pct", 0, 1000), ("min_target", 0, 100_000), ("option_min", 0, 100_000), ("option_max", 0, 100_000), ("trail_from", 0, 1000), ("trail_gap", 1, 1000), ("safety_pct", 0, 100), ("turn_wait", 0, 600), ("trend_minutes", 1, 600), ("weakness", 0, 75), ("stable_minutes", 1, 600), ("shift_minutes", 1, 600), ("day_minutes", 1, 600), ("new_minutes", 1, 600), ("old_minutes", 1, 600), ("rise", RISES[0], RISES[-1]), ("across", 1, 10)):
        if isinstance(cfg[k], bool) or not isinstance(cfg[k], (int, float)) or not low <= cfg[k] <= high:
            raise ValueError(f"{k}: not a valid number")
    return cfg | {"rise": int(cfg["rise"]), "across": int(cfg["across"]), "exit_on_event": bool(cfg["exit_on_event"]), "use_new": bool(cfg["use_new"]), "use_old": bool(cfg["use_old"]), "use_chain": bool(cfg["use_chain"]), "use_game": bool(cfg["use_game"]), "use_trend": bool(cfg["use_trend"]), "use_day": bool(cfg["use_day"]), "use_stable": bool(cfg["use_stable"]), "or_stable": bool(cfg["or_stable"]), "trend_minutes": int(cfg["trend_minutes"]), "stable_minutes": int(cfg["stable_minutes"]), "shift_minutes": int(cfg["shift_minutes"])}


# ------------------------------------------------------------------------------
#  THE EVENTS AND THE LINES
# ------------------------------------------------------------------------------
class Ages:
    """When the present event of each side was created: the time of its row in the events list."""

    def __init__(self):
        self.now: dict[str, tuple] = {}           # side -> (event, second)
        self.moving: dict[str, tuple] = {}        # side -> the shift that is not listed yet, (event, second it began)

    def since(self, code: str, strike: float, e: dict, s: int) -> int:
        key = (strike, e["state"], e["origin"], e["challenger"] if e["state"] in ("WTT", "WTB") else None)
        if e["moving"]:
            if self.moving.get(code, (None,))[0] != key:
                self.moving[code] = (key, s)
            return s
        began = self.moving.pop(code, (None, s))
        if self.now.get(code, (None,))[0] != key:
            self.now[code] = (key, began[1] if began[0] == key else s)
        return self.now[code][1]


def read(levels: dict | None, cfg: dict, ages: Ages, s: int) -> dict | None:
    """Both sides at second s: strike, event, when it was created and what it counts as (+1 bullish, -1 bearish, 0 not used or
    not settled). None while a side is missing."""
    out = {}
    for name, code in (("support", "S"), ("resistance", "R")):
        side = (levels or {}).get(name)
        now = state_for(side, cfg["rise"]) if side else None
        if now is None:
            return None
        key = f"{code}_{now['origin'] + '_' if now['origin'] else ''}{now['state']}"
        out[code] = {"event": {"state": now["state"], "origin": now["origin"]}, "key": key, "challenger": now.get("challenger"), "pct": now.get("pct"), "moving": now["moving"],
                     "strike": float(side["strike"]), "since": ages.since(code, side["strike"], now, s), "own": 0, "trend": now.get("trend"), "steady": now.get("steady") or (None,) * 3, "up": now.get("up"), "down": now.get("down"),
                     "dir": 0 if now["moving"] else 1 if key in cfg["bullish"] else -1 if key in cfg["bearish"] else 0}
        if (cfg["use_new"] or cfg["use_old"]) and not now["moving"] and not out[code]["dir"]:
            out[code]["own"] = EVENTS[key]                   # counts while it is new or old enough, see way_of()
    out["shift"] = levels.get("oi_shift")
    return out


def expiry_lines(close: float | None) -> list[tuple[int, float, float | None]]:
    """(BUY / SELL, line, next line). Which of the two roles a line has follows from the side the price comes from."""
    if not close:
        return []
    at = [x for x in (round(close + s, 2) for s in (*(-s for s in reversed(EXPIRY_STEPS)), *EXPIRY_STEPS)) if x > 0]
    return [(BUY, x, at[i + 1] if i + 1 < len(at) else None) for i, x in enumerate(at)] \
        + [(SELL, x, at[i - 1] if i else None) for i, x in enumerate(at)]


def way_of(side: dict, cfg: dict, s: int) -> int:
    """+1 bullish, -1 bearish, 0 not used: by the lists, or by its own signal while a not used event is new (use_new) or old enough (use_old)."""
    if side["dir"] or not side["own"]:
        return side["dir"]
    age = s - side["since"]
    return side["own"] if (cfg["use_new"] and age < cfg["new_minutes"] * 60) or (cfg["use_old"] and age >= cfg["old_minutes"] * 60) else 0


def strong(event: dict) -> int:
    """+1 2x Bullish, Bull Run or 2x Bull Run, -1 2x Bearish, Blood Bath or 2x Blood Bath, else 0: by the signal itself, whatever
    list the event is in."""
    return {("BOTTOM", "SHIFT"): 1, ("BOTTOM", "STRONG"): 1, ("BOTTOM", "WTT"): 1, ("TOP", "SHIFT"): -1, ("TOP", "STRONG"): -1, ("TOP", "WTB"): -1}.get((event["origin"], event["state"]), 0)


def preferred(ce: int, pe: int) -> int:
    """The trade the OI shift prefers: BUY, SELL or 0 = both. ce, pe: +1 moved to higher strikes, -1 to lower ones, 0 stable."""
    return 0 if ce < 0 < pe else ce or pe


def giving_way(side: dict, way: int, cfg: dict, s: int) -> bool:
    """The event of this side speaks against the trade. Is it a friendly one that loses control, or is stable? `ahead`: the strikes
    in the direction of the trade (SELL: below the level), `behind`: those that would move the level against it."""
    state, only = side["event"]["state"], side["key"] in cfg["decreasing"]
    if not only and side["key"] not in cfg["friendly"]:
        return False
    moving = state in ("WTT", "WTB")
    if moving and state != RISING[way]:
        return False
    if only:                                                     # what pulls the level against the trade: the WTT / WTB % or the strike behind
        i = 0 if moving else 1 if way == SELL else 2
        pull = (side["trend"], side["up"], side["down"])[i]
        return pull == "falling" or cfg["or_stable"] and pull != "rising" and side["steady"][i] == "flat"
    stable = cfg["use_stable"] and s - side["since"] >= cfg["trend_minutes"] * 60
    if moving:
        return side["trend"] == "falling" or stable and side["trend"] == "flat"
    ahead, behind = (side["down"], side["up"]) if way == SELL else (side["up"], side["down"])
    return behind != "rising" and (ahead == "rising" or stable and ahead != "falling")


def expected(side: dict, cfg: dict) -> float:
    """Expected top (resistance) or bottom (support), as on the chart: expectedPrice() in web/src/orderflow/srLines.ts."""
    return round(side["strike"] + max(0.0, side["pct"] - cfg["weakness"]) * (side["challenger"] - side["strike"]) * 0.016, 2)


def limit(side: dict, cfg: dict) -> float:
    """use_chain: no BUY at or above it (side = resistance), no SELL at or below it (side = support)."""
    level, state = side["strike"], side["event"]["state"]
    if side["moving"] or state not in ("WTT", "WTB") or side["trend"] != "rising" or side["challenger"] is None or side["pct"] is None:
        return level
    weak, end = side["challenger"], expected(side, cfg)
    if state == ("WTT" if side["key"][0] == "R" else "WTB"):         # it is moving out of the way: there is more room
        return round((level + weak + end) / 3, 2)
    return min(weak, end) if state == "WTB" else max(weak, end)      # it is coming closer


def chain_lines(now: dict, cfg: dict) -> list[tuple[int, float, tuple, str]]:
    """The chosen lines of the option chain: (BUY / SELL, line, which one it is, kind). None of a side whose shift may not last."""
    out = []
    for way, code in ((BUY, "S"), (SELL, "R")):
        side, seen = now[code], set()
        if side["moving"]:
            continue
        level, weak = side["strike"], side["challenger"] if side["event"]["state"] in ("WTT", "WTB") and side["pct"] is not None else None
        end = level if weak is None else expected(side, cfg)
        at = {"level": level, "weak": weak, "expected": end, "average": level if weak is None else round((level + weak + end) / 3, 2)}
        for kind, line in at.items():
            if kind in cfg["lines"] and line is not None and line not in seen:
                seen.add(line)
                out.append((way, line, (kind, level, None if kind == "level" else weak), kind))
    return out


def refused(now: dict, way: int, price: float, cfg: dict, s: int) -> str | None:
    """Why a touched line is not traded, or None."""
    own, other = (now["S"], now["R"]) if way == BUY else (now["R"], now["S"])
    if way_of(own, cfg, s) != way:
        return "EVENTS"
    if cfg["check"] == "both" and (says := way_of(other, cfg, s)) != way:
        if not says:
            return "EVENTS"
        if not giving_way(other, way, cfg, s):
            return "RESISTANCE STILL BEARISH" if way == BUY else "SUPPORT STILL BULLISH"
    if cfg["check"] == "guard" and -way in (strong(own["event"]), strong(other["event"])):
        return "BLOOD BATH" if way == BUY else "BULL RUN"
    if cfg["use_trend"]:
        for code, name in (("S", "SUPPORT"), ("R", "RESISTANCE")):
            if now[code]["event"]["state"] == RISING[way] and now[code]["trend"] == "rising":
                return f"{name} {RISING[way]} RISING"
    for kind in OI_SHIFT[cfg["oi_shift"]]:
        if now["shift"] and preferred(*now["shift"][kind]) == -way:
            return f"{'OI' if kind == 'oi' else 'OI CHANGE'} {'DOWN' if way == BUY else 'UP'}"
    if cfg["use_chain"] and way == BUY and price >= limit(now["R"], cfg):
        return "ABOVE RESISTANCE"
    if cfg["use_chain"] and way == SELL and price <= limit(now["S"], cfg):
        return "BELOW SUPPORT"
    return None


def game_snap(levels: dict | None, rise: int) -> dict | None:
    """Both sides as accuracy.py reads them (the event of this `rise`), None while one is missing or its shift is not settled."""
    out = {}
    for name in ("support", "resistance"):
        side = (levels or {}).get(name)
        e = state_for(side, rise) if side else None
        if e is None or e["moving"]:
            return None
        out[name] = {"strike": float(side["strike"]), "events": [e]}
    return out


def second_of(day_start: int, clock: str) -> int:
    """Seconds from the start of the session to a time of that day."""
    at = datetime.fromtimestamp(day_start / 1000, IST).replace(hour=int(clock[:2]), minute=int(clock[3:]), second=0, microsecond=0)
    return int(at.timestamp() * 1000 - day_start) // 1000


# ------------------------------------------------------------------------------
#  THE ALGO
# ------------------------------------------------------------------------------
class Run:
    """One session. feed() takes the next seconds, view() tells where it stands, finish() closes it at the end of the day.
    The result does not depend on how the session is cut into pieces."""

    def __init__(self, start: int, cfg: dict, expiry_close: float | None, level_step: int, index: bool = True, desk: Desk | None = None):
        self.start, self.cfg, self.level_step = start, cfg, level_step
        self.fixed = [(way, line, goal, line, "expiry") for way, line, goal in expiry_lines(expiry_close)] if "expiry" in cfg["lines"] else []
        self.moves = any(k != "expiry" for k in cfg["lines"])
        self.lines = self.fixed                      # (BUY / SELL, line, next line, which one it is, kind)
        self.desk = desk                             # the option orders that go with the trades
        self.too_far = TOO_FAR[index]
        self.first, self.until = second_of(start, cfg["from_time"]), second_of(start, cfg["to_time"])
        self.levels: list = []                       # S/R, one per level_step seconds
        self.trades: list[dict] = []                 # closed ones
        self.notes: list[dict] = []                  # touches that were not traded, and why
        self.shadows: list[dict] = []                # those notes followed as if traded, until their target or the day's end
        self.trade: dict | None = None               # the open trade
        self.seconds = 0                             # how far it has got
        self.last: tuple[int, float] | None = None   # (second, price) of the newest price
        self.used: set = set()                       # lines that wait for a candle to close on the other side again
        self.now, self.at, self.ages = None, -1, Ages()
        self.against = {BUY: 0, SELL: 0}             # seconds since the open in which the other side spoke against this trade
        self.over: set = set()                       # directions that a never_today event has ended
        self.memory, self.game = Memory(cfg["game_stop"]), ([], [])   # use_game: shifts and the whole-day stop; (bullish, bearish) reasons now

    def ms(self, s: int) -> int:
        return self.start + s * 1000

    def _close(self, s: int, price: float, why: str) -> None:
        self.trades.append(self._result(self.trade, s, price, why) | ({"option": self.desk.sell(s, why)} if self.desk else {}))
        self.trade = None

    def _result(self, trade: dict, s: int, price: float, why: str) -> dict:
        t = {k: v for k, v in trade.items() if k not in ("way", "turned", "opt_paid")}
        points = round((price - t["entry"]) * trade["way"], 2)
        return t | {"exit_time": self.ms(s), "exit": price, "result": why, "points": points, "pct": round(points / t["entry"] * 100, 3)}

    def feed(self, prices, levels: list) -> None:
        """prices: one per second, NaN = none; levels: those of the steps that begin in these seconds."""
        self.levels += levels
        cfg = self.cfg
        for s, price in enumerate(prices, self.seconds):
            price = round(float(price), 2)
            if price != price:                                   # no price yet
                continue
            was = self.last[1] if self.last else None
            if self.shadows:
                self._follow(price)
            # ---- a 1-minute candle closed: which lines can be touched again?
            if self.used and s // 60 != self.last[0] // 60:
                at = {(way, key): line for way, line, _, key, _ in self.lines}
                self.used = {x for x in self.used if x in at and not (was - at[x]) * x[0] > 0}
            self.last = (s, price)
            i = min(s // self.level_step, len(self.levels) - 1)
            fresh = i != self.at
            if fresh:
                if cfg["use_game"]:
                    for j in range(self.at + 1, i + 1):          # every step in order: the memory must see them all
                        snap = game_snap(self.levels[j], cfg["rise"])
                        if snap:
                            extra, now_ = self.memory.update(snap), pressure(snap)
                            self.game = (now_[0] + extra[0], now_[1] + extra[1])
                self.at, self.now = i, read(self.levels[i], cfg, self.ages, s)
                if self.moves:
                    self.lines = self._lines()
                for way, code in ((SELL, "S"), (BUY, "R")) if self.now else ():
                    other = self.now[code]
                    if other["dir"] == -way:
                        self.against[way] += self.level_step
                    if other["key"] in cfg["never_today"] and not other["moving"]:
                        self.over.add(way)
            now, trade = self.now, self.trade

            # ---- THE OPEN TRADE
            if trade:
                way = trade["way"]
                move = round((price - trade["entry"]) * way, 2)
                trade["best"], trade["worst"] = max(trade["best"], move), min(trade["worst"], move)
                bid = self.desk.bid(s) if self.desk and "opt_target" in trade else None
                if bid is not None and (floor := self._floor(trade, bid)) is not None and bid <= floor:
                    self._close(s, price, "TRAIL" if trade["opt_best"] >= cfg["trail_from"] > 0 else "STOP")
                elif bid is not None and trade["opt_target"] is not None and bid >= trade["opt_target"]:
                    self._close(s, price, "TARGET")
                elif bid is not None and trade["opt_stop"] is not None and bid <= trade["opt_stop"]:
                    self._close(s, price, "STOP")
                elif trade["target"] is not None and (price - trade["target"]) * way >= 0:
                    self._close(s, price, "TARGET")
                elif trade["stop"] is not None and (price - trade["stop"]) * way <= 0:
                    self._close(s, price, "STOP")
                elif cfg["exit_on_event"] and now:
                    if way_of(now["S" if way == BUY else "R"], cfg, s) != -way:
                        trade["turned"] = None
                    else:
                        if trade["turned"] is None:
                            trade["turned"] = s
                        if move >= 0 or s - trade["turned"] >= cfg["turn_wait"] * 60:
                            self._close(s, price, "EVENT")

            # ---- A LINE IS TOUCHED
            elif was is not None and was != price and now and self.first <= s < self.until:
                self._touch(s, was, price)
            if self.desk and fresh and not self.trade:
                self._plan(s, price)
        self.seconds += len(prices)

    def _lines(self) -> list:
        """The expiry lines and those of the option chain as they are now, each with its next line."""
        chain, out = chain_lines(self.now, self.cfg) if self.now else [], []
        for way, line, goal, key, kind in self.fixed + [(way, line, None, key, kind) for way, line, key, kind in chain]:
            ends = [x for w, x, *_ in chain if w == -way] + ([x for w, x, *_ in self.fixed if w == way] if kind != "expiry" else [])
            ends = [x for x in ends if (x - line) * way >= GOAL_GAP * line] + ([goal] if goal else [])
            out.append((way, line, min(ends, key=lambda x: (x - line) * way, default=None), key, kind))
        return out

    def _refused(self, way: int, price: float, goal: float | None, s: int) -> str | None:
        """Why there is no trade at this price, or None."""
        cfg = self.cfg
        if no := refused(self.now, way, price, cfg, s):
            return no
        if way in self.over:
            return "NEVER TODAY"
        if cfg["use_game"]:
            if ("BUY" if way == BUY else "SELL") in self.memory.stop:
                return "GAME NO BUY TODAY" if way == BUY else "GAME NO SELL TODAY"
            if self.game[1 if way == BUY else 0]:
                return "GAME PRESSURE DOWN" if way == BUY else "GAME PRESSURE UP"
        if cfg["use_day"] and self.against[way] >= cfg["day_minutes"] * 60:
            return "DAY BEARISH" if way == BUY else "DAY BULLISH"
        if not cfg["target_points"] and (goal is None or (goal - price) * way <= 0):
            return "NO TARGET"
        return "SMALL TARGET" if round(cfg["target_points"] or (goal - price) * way, 2) < cfg["min_target"] else None

    def _target(self, way: int, price: float, goal: float | None) -> float:
        """The index's target. On the option (exit_on) the own points are the option's: the index aims at its next line."""
        if self.cfg["exit_on"] == "option" and self.desk and goal is not None:
            return goal
        return round(price + way * self.cfg["target_points"], 2) if self.cfg["target_points"] else goal

    def _plan(self, s: int, price: float) -> None:
        """Which lines would be traded now? The next one on each side of the price."""
        if s >= self.until:
            self.desk.cancel_all(s, "TIME OVER")
        elif s >= self.first and self.now:
            wants = {}
            for way in (BUY, SELL):
                near = min((x for x in self.lines if x[0] == way and (price - x[1]) * way > 0 and (way, x[3]) not in self.used),
                           key=lambda x: (price - x[1]) * way, default=None)
                if near:
                    no = self._refused(way, near[1], near[2], s)
                    wants[way] = near[1], None if no else self._target(way, near[1], near[2]), no
            self.desk.plan(s, price, wants)

    def _touch(self, s: int, was: float, price: float) -> None:
        cfg, now, why = self.cfg, self.now, None
        for way, line, goal, key, kind in self.lines:
            if not (was - line) * way > 0 >= (price - line) * way or (way, key) in self.used:
                continue
            self.used.add((way, key))
            if self.trade:
                continue
            facts = {"action": "BUY" if way == BUY else "SELL", "line": line, "kind": kind,
                     "support": now["S"]["event"], "resistance": now["R"]["event"]}
            no = self._refused(way, price, goal, s)
            if not no and abs(price - line) > self.too_far * price:
                no = "JUMPED"
            if no:
                why = why or {**facts, "time": self.ms(s), "reason": no, "goal": goal}
                if self.desk:
                    self.desk.touched(s, way, line, no)
            else:
                target = self._target(way, price, goal)
                stop = abs(target - price) * cfg["stop_pct"] / 100 or cfg["stop_points"]
                self.trade = {**facts, "way": way, "turned": None, "entry_time": self.ms(s), "entry": price, "best": 0.0, "worst": 0.0,
                              "target": target,
                              "stop": round(price - way * stop, 2) if stop else None}
                if self.desk:
                    self.desk.buy(s, price, way, line, target)
                    if cfg["exit_on"] == "option" and self.desk.held:
                        self._option_exits(goal)
        if why and not self.trade:
            way = BUY if why["action"] == "BUY" else SELL
            target = self._target(way, price, why.pop("goal")) if why["reason"] != "NO TARGET" else None
            why |= {"entry": price, "would_target": target, "best": 0.0, "worst": 0.0, "would": None, "would_points": None}
            self.notes.append(why)
            self.shadows.append(why)

    def _follow(self, price: float) -> None:
        """The not traded touches, as if they had been traded."""
        left = []
        for n in self.shadows:
            way = BUY if n["action"] == "BUY" else SELL
            move = round((price - n["entry"]) * way, 2)
            n["best"], n["worst"] = max(n["best"], move), min(n["worst"], move)
            if n["would_target"] is not None and (price - n["would_target"]) * way >= 0:
                n["would"], n["would_points"] = "TARGET", move
            else:
                left.append(n)
        self.shadows = left

    def _option_exits(self, goal: float | None) -> None:
        """Target and stop loss on the option bought: its own points from the price paid (0 = the index's next line, no stop)."""
        cfg, t, o = self.cfg, self.trade, self.desk.held
        paid = o["paid"]
        aim = paid + cfg["target_points"] if cfg["target_points"] else o["aim"] if o["aim"] > paid else None
        stop = (aim - paid) * cfg["stop_pct"] / 100 if cfg["stop_pct"] and aim else cfg["stop_points"]
        t["opt_target"] = round(aim, 2) if cfg["target_points"] else None
        t["opt_stop"] = round(max(paid - stop, 0.05), 2) if stop else None
        t["target"] = goal if not cfg["target_points"] and not cfg["trail_from"] else None   # the index's next line, or only the option's
        t["stop"] = None
        t["opt_paid"], t["opt_best"] = paid, 0.0

    def _floor(self, t: dict, bid: float) -> float | None:
        """The option's price at which the trailing stop or the safety stop sells it, or None."""
        cfg = self.cfg
        if "opt_paid" not in t:
            return None
        paid = t["opt_paid"]
        t["opt_best"] = max(t["opt_best"], (bid / paid - 1) * 100)
        at = [paid * (1 - cfg["safety_pct"] / 100)] if cfg["safety_pct"] else []
        if cfg["trail_from"] and t["opt_best"] >= cfg["trail_from"]:
            at.append(paid * (1 + max(0.0, t["opt_best"] - cfg["trail_gap"]) / 100))
        return max(at) if at else None

    def finish(self) -> None:
        if self.trade:
            self._close(*self.last, "DAY END")
        if self.desk and self.last:
            self.desk.cancel_all(self.last[0], "DAY END")
        for n in self.shadows:
            n["would"], n["would_points"] = "DAY END", round((self.last[1] - n["entry"]) * (1 if n["action"] == "BUY" else -1), 2)
        self.shadows = []

    def view(self) -> dict:
        """trades: closed; open: the running one with its profit or loss at the newest price; at: how far the session is tested."""
        return {"trades": list(self.trades), "notes": [dict(n) for n in self.notes], "summary": summary(self.trades),
                "open": self._result(self.trade, *self.last, "OPEN") | ({"option": self.desk.result(self.last[0])} if self.desk else {}) if self.trade else None,
                "orders": self.desk.view() if self.desk else [],
                "at": self.ms(self.last[0]) if self.last else None}


def run(day, settings: dict | None = None) -> dict:
    """A whole session at once. day: .start (ms), .price (one per second, NaN = none), .levels (S/R, one per .level_step seconds),
    .expiry_close (the underlying's close on its last expiry day)."""
    r = Run(day.start, DEFAULTS | (settings or {}), day.expiry_close, day.level_step)
    r.feed(day.price, day.levels)
    r.finish()
    return r.view()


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
            "pct": round(sum(t["pct"] for t in trades), 2), "option": option_summary(trades),
            "target": count("TARGET"), "stop": count("STOP"), "event": count("EVENT"), "trail": count("TRAIL"), "day_end": count("DAY END")}
