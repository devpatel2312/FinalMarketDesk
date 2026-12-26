"""Chart of accuracy + game of percentage: which way may the algo trade now?

Rule A (chart of accuracy): the support and resistance states (SHIFT counts as STRONG) give one of 9 scenarios:
    1 Strong/Strong -> both ways, rule B decides     6 WTT/WTT -> bull run, bullish only
    2 WTT/Strong, 3 Strong/WTT -> bullish only       7 WTB/WTB -> blood bath, bearish only
    4 WTB/Strong, 5 Strong/WTB -> bearish only       8 WTT/WTB, 9 WTB/WTT -> confusing market, no trade

Rule B (game of percentage): each side says where the % of its strongest strike above ("up") and below ("down") its level went
over the look-back (rising / flat / falling, from the level data). A rising strike above = bullish pressure, below = bearish.
    Strong/Strong: only bullish pressure -> BUY, only bearish -> SELL, both -> NONE, none -> BOTH (buy at support, sell at resistance)
    Bullish scenarios: no BUY while any strike below (support or resistance side) is rising.
    Bearish scenarios: no SELL while any strike above is rising.
"""
from __future__ import annotations

SCENARIOS = {
    ("STRONG", "STRONG"): (1, "BOTH"), ("WTT", "STRONG"): (2, "BUY"), ("STRONG", "WTT"): (3, "BUY"),
    ("WTB", "STRONG"): (4, "SELL"), ("STRONG", "WTB"): (5, "SELL"), ("WTT", "WTT"): (6, "BUY"),
    ("WTB", "WTB"): (7, "SELL"), ("WTT", "WTB"): (8, "NONE"), ("WTB", "WTT"): (9, "NONE"),
}
NAMES = {1: "both sides", 2: "bullish", 3: "bullish", 4: "bearish", 5: "bearish", 6: "bull run", 7: "blood bath",
         8: "confusing market", 9: "confusing market"}


def _event(level: dict | None) -> dict | None:
    return level["events"][0] if level and level.get("events") else None


def _state(e: dict) -> str:
    return "STRONG" if e["state"] == "SHIFT" else e["state"]


def scenario(now: dict) -> int | None:
    """1-9 for a level snapshot ({"support": ..., "resistance": ...}); None while a side is missing."""
    s, r = _event(now.get("support")), _event(now.get("resistance"))
    if not s or not r:
        return None
    return SCENARIOS.get((_state(s), _state(r)), (None,))[0]


def pressure(now: dict) -> tuple[list[str], list[str]]:
    """(bullish reasons, bearish reasons): which challengers are rising, above or below each level."""
    bull, bear = [], []
    for key, name in (("support", "support"), ("resistance", "resistance")):
        e = _event(now.get(key)) or {}
        if e.get("up") == "rising":
            bull.append(f"{name}: strike above rising")
        if e.get("down") == "rising":
            bear.append(f"{name}: strike below rising")
    return bull, bear


STOP_MODES = ("day", "falls", "strong", "third")    # how the whole-day stop ends, see Memory
SIDE_OF = {"BUY": ("support", "WTB"), "SELL": ("resistance", "WTT")}


class Memory:
    """What a shift leaves behind (game of percentage, steps 3-6). Feed every snapshot of the day in order.

    Support shifts DOWN: the old support is now the strongest strike above the new one ("up"). While its % keeps falling (or is
    gone) that is bearish pressure, even when support looks like WTT (step 3-4); a Strong shifted from top is noted as stronger
    (step 5). It ends when that strike is stable or rising again (step 4/6: buyers are back), or support shifts back up.
    Mirror: resistance shifts UP -> bullish pressure while the old resistance below keeps falling.

    Whole-day stop (step 7): support shifted down today and later turns WTB toward a strike below the new support (heading lower
    again) -> no BUY for the rest of the day. Mirror: resistance shifted up and later turns WTT toward a strike above the new
    resistance -> no SELL for the rest of the day. Use a new Memory each day.
    `release` says when that stop ends: "day" never (the rest of the day), "falls" when that WTB (WTT) % falls again, "strong"
    when the level is Strong (or freshly shifted) again, "third" it only begins the 3rd time the same move happens that day."""

    def __init__(self, release: str = "day"):
        self.release, self.times = release, {"BUY": 0, "SELL": 0}
        self.strike = {"support": None, "resistance": None}
        self.after = {"support": None, "resistance": None}       # the old level, while its memory lasts
        self.moved = {"support": None, "resistance": None}       # the first outward shift of the day (old, new)
        self.stop: dict[str, str] = {}                           # "BUY" / "SELL" -> why, for the rest of the day

    def update(self, now: dict) -> tuple[list[str], list[str]]:
        before = set(self.stop)
        out = self._update(now)
        for no in set(self.stop) - before:                        # a new stop
            self.times[no] += 1
            if self.release == "third" and self.times[no] < 3:
                del self.stop[no]
                self.moved[SIDE_OF[no][0]] = None                 # it counts again after the next shift
        for no in list(self.stop):
            e = _event(now.get(SIDE_OF[no][0])) or {}
            if (self.release == "falls" and e.get("state") == SIDE_OF[no][1] and e.get("trend") == "falling") or \
                    (self.release == "strong" and e.get("state") in ("STRONG", "SHIFT")):
                del self.stop[no]
        return out

    def _update(self, now: dict) -> tuple[list[str], list[str]]:
        bull, bear = [], []
        for key, away, against in (("support", "up", bear), ("resistance", "down", bull)):
            lv = now.get(key)
            e = _event(lv)
            if not e:
                continue
            old, new = self.strike[key], lv["strike"]
            if old is not None and new != old:
                outward = new < old if key == "support" else new > old
                self.after[key] = old if outward else None
                if outward and self.moved[key] is None:
                    self.moved[key] = (old, new)
            self.strike[key] = new
            no, turn = ("BUY", "WTB") if key == "support" else ("SELL", "WTT")
            ch = e.get("challenger")
            if self.moved[key] and e["state"] == turn and ch is not None and no not in self.stop:
                a, b = self.moved[key]                             # the challenger must go past the new level
                if (ch < b and new <= b) if key == "support" else (ch > b and new >= b):
                    self.stop[no] = (f"no {no.lower()} today: {key} shifted {'down' if key == 'support' else 'up'} "
                                     f"({a:g} -> {b:g}) and turned {turn} toward {ch:g}")
            was = self.after[key]
            if was is None:
                continue
            if e.get(away) in ("flat", "rising"):
                self.after[key] = None                             # the old level holds again: memory over
                continue
            word = "down" if key == "support" else "up"
            extra = ", strong shifted from " + ("top" if key == "support" else "bottom") \
                if e["state"] == "STRONG" and e.get("origin") in ("TOP", "BOTTOM") else ""
            against.append(f"{key} shifted {word} from {was:g}, old {key} % falling{extra}")
        return bull, bear


def decide(now: dict, history: Memory | None = None) -> tuple[str, str]:
    """("BUY" | "SELL" | "BOTH" | "NONE", reason). Pass one Memory per day (the same object every step) for the shift memory."""
    extra = history.update(now) if history is not None else ([], [])
    way, why = _choose(now, extra)
    for no in (history.stop if history is not None else {}):
        if way == no:
            way, why = "NONE", f"{why}; {history.stop[no]}"
        elif way == "BOTH":
            way, why = ("SELL" if no == "BUY" else "BUY"), f"{why}; {history.stop[no]}"
    return way, why


def _choose(now: dict, extra: tuple) -> tuple[str, str]:
    n = scenario(now)
    if n is None:
        return "NONE", "no support or resistance yet"
    way = SCENARIOS[next(k for k, v in SCENARIOS.items() if v[0] == n)][1]
    head = f"{n}: {NAMES[n]}"
    if way == "NONE":
        return "NONE", head
    bull, bear = pressure(now)
    bull, bear = bull + extra[0], bear + extra[1]
    if n == 1:
        if bull and bear:
            return "NONE", f"{head}, pressure both ways ({'; '.join(bull + bear)})"
        if bull:
            return "BUY", f"{head}, bullish pressure ({'; '.join(bull)})"
        if bear:
            return "SELL", f"{head}, bearish pressure ({'; '.join(bear)})"
        return "BOTH", f"{head}, no pressure"
    if way == "BUY" and bear:
        return "NONE", f"{head}, wait: {'; '.join(bear)}"
    if way == "SELL" and bull:
        return "NONE", f"{head}, wait: {'; '.join(bull)}"
    return way, head
