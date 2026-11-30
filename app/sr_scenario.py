"""USE_MOCK scenario player (docs/SR_SPEC.md section 2): a scripted chain that walks the support and
the resistance through EVERY state, so each colour can be seen within about a minute. It loops.

It runs its own SREngine with demo timings (settle 4 s, hold 1 s) - the live engines and their
config are not touched. Strikes 24,000-26,000 (step 100), price fixed at 25,010 (ATM 25,000):
support scans puts 25,100 and below, resistance scans calls 24,900 and above.
"""
from __future__ import annotations

import time
from datetime import datetime

from .settings import IST
from .sr_engine import SRConfig, SREngine
from .sr_story import build_story

STRIKES = [24000.0 + 100 * i for i in range(21)]
PRICE = 25010.0
BASE = 100.0

# (title, puts {strike: value}, calls {strike: value}, expected support state, expected resistance state)
# value is used for both OI and volume, so every level is "OI+VOL".
STEPS: list[tuple[str, dict, dict, str, str]] = [
    ("Strong: no challenger at 75%",
     {24800: 1000}, {25300: 1000}, "S_STRONG", "R_STRONG"),
    ("WTT: a strike ABOVE the level reaches 85%",
     {24800: 1000, 24900: 850}, {25300: 1000, 25400: 850}, "S_WTT", "R_WTT"),
    ("Shift up (bottom to top): the level moves one strike up",
     {24800: 700, 24900: 1200}, {25300: 700, 25400: 1200}, "S_SHIFT_UP", "R_SHIFT_UP"),
    ("Shift up, then WTT again (x3)",
     {24800: 300, 24900: 1200, 25000: 950}, {25300: 300, 25400: 1200, 25500: 950}, "S_SHIFT_UP_WTT", "R_SHIFT_UP_WTT"),
    ("WTB: a strike BELOW the level reaches 79% (plain WTB after a shift up)",
     {24800: 950, 24900: 1200, 25000: 300}, {25300: 950, 25400: 1200, 25500: 300}, "S_WTB", "R_WTB"),
    ("Shift down (top to bottom): the level moves one strike down",
     {24800: 1400, 24900: 700, 25000: 100}, {25300: 1400, 25400: 700, 25500: 100}, "S_SHIFT_DOWN", "R_SHIFT_DOWN"),
    ("Shift down, then WTB again (x2)",
     {24700: 1100, 24800: 1400, 24900: 300}, {25200: 1100, 25300: 1400, 25400: 300}, "S_SHIFT_DOWN_WTB", "R_SHIFT_DOWN_WTB"),
    ("Back to strong: challengers fade",
     {24800: 1400}, {25300: 1400}, "S_STRONG", "R_STRONG"),
]


def chain_for(step: int) -> tuple[dict, dict]:
    _, puts, calls, _, _ = STEPS[step]
    p = {k: (puts.get(k, BASE), puts.get(k, BASE)) for k in STRIKES}
    c = {k: (calls.get(k, BASE), calls.get(k, BASE)) for k in STRIKES}
    return c, p


class ScenarioPlayer:
    def __init__(self, env: str, step_seconds: float = 8.0):
        self.env = env
        self.step_s = step_seconds
        self.restart()

    def restart(self) -> None:
        # demo timings; samples every 2 s so the % chart fills within one loop
        cfg = SRConfig(settle_s=4, min_hold_s=1, shift_margin_pct=2, depth=0, sample_s=2)
        self.engine = SREngine("SCENARIO", "demo", "spot", self.env, cfg)
        self.engine.set_step(STRIKES)
        self.started = time.time()
        self.events: list[dict] = []        # in memory only - the scenario is never stored
        self.samples: list[dict] = []

    def step_index(self, now: float | None = None) -> int:
        now = time.time() if now is None else now
        return int((now - self.started) // self.step_s) % len(STEPS)

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        calls, puts = chain_for(self.step_index(now))
        self.events += self.engine.evaluate(calls, puts, PRICE, int(now * 1000), datetime.now(IST).date().isoformat())
        self.samples += self.engine.samples(int(now * 1000))
        if len(self.events) > 5000:          # bounded: about an hour of looping
            del self.events[:1000]
        if len(self.samples) > 5000:
            del self.samples[:1000]

    def story(self, now: float | None = None) -> dict:
        """Same shape as /api/sr/story, for the scripted scenario."""
        now = time.time() if now is None else now
        st = build_story(self.events, self.samples, int(now * 1000), 100.0)
        st.update(symbol="SCENARIO", expiry="demo", date=datetime.now(IST).date().isoformat(),
                  threshold=self.engine.cfg.threshold, scenario=True)
        return st

    def current(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        i = self.step_index(now)
        title, _, _, exp_s, exp_r = STEPS[i]
        out = self.engine.current(int(now * 1000))
        elapsed = (now - self.started) % self.step_s
        out["scenario"] = {"step": i + 1, "steps": len(STEPS), "title": title,
                           "expect": {"support": exp_s, "resistance": exp_r},
                           "next_in": round(self.step_s - elapsed, 1), "step_seconds": self.step_s}
        return out
