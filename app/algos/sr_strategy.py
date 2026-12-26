"""Backtest the support/resistance scenario strategy from accuracy.py."""
from __future__ import annotations

from . import accuracy
from .expiry_lines import second_of, summary as trade_summary

ID = "sr_strategy"
NAME = "S/R Strategy"
ABOUT = "Trades the support/resistance scenario and percentage-pressure rules. Signals are calculated from each completed S/R step."
USE_OPTIONS = False

DEFAULTS = {
    "rise": 10,
    "from_time": "09:20",
    "to_time": "15:15",
    "across": 1,
    "trend_minutes": 30,
    "use_game": True,
    "use_trend": True,
    "oi_shift": "off",
    "checks": [],
    "box_target": False,
    "option_min": 5,
    "option_max": 0,
    "target_points": 0,
    "stop_points": 0,
    "min_target_points": 0,
    "wait_minutes": 0,
    "use_game": True,
    "exit_on_signal": True,
    "exit_on_smaller_move": False,
    "keep_next_day": False,
    "book_target_once_per_line": False,
    "trade_once_per_line": False,
}


def clean(given: dict) -> dict:
    cfg = DEFAULTS | {k: v for k, v in dict(given or {}).items() if k in DEFAULTS}
    for key in ("from_time", "to_time"):
        value = cfg[key]
        if not isinstance(value, str) or len(value) != 5 or value[2] != ":" or not value[:2].isdigit() or not value[3:].isdigit() or not (0 <= int(value[:2]) <= 23 and 0 <= int(value[3:]) <= 59):
            raise ValueError(f"{key}: enter a valid HH:MM time")
    if cfg["from_time"] >= cfg["to_time"]:
        raise ValueError("from_time must be earlier than to_time")
    for key in ("rise", "target_points", "stop_points", "min_target_points", "wait_minutes"):
        value = cfg[key]
        maximum = 20 if key == "rise" else 600 if key == "wait_minutes" else 100_000
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < (1 if key == "rise" else 0) or value > maximum:
            raise ValueError(f"{key}: not a valid number")
    cfg["rise"] = int(cfg["rise"])
    cfg["wait_minutes"] = int(cfg["wait_minutes"])
    cfg["target_points"] = float(cfg["target_points"])
    cfg["stop_points"] = float(cfg["stop_points"])
    cfg["min_target_points"] = float(cfg["min_target_points"])
    cfg["use_game"] = bool(cfg["use_game"])
    cfg["exit_on_signal"] = bool(cfg["exit_on_signal"])
    cfg["exit_on_smaller_move"] = bool(cfg["exit_on_smaller_move"])
    cfg["keep_next_day"] = bool(cfg["keep_next_day"])
    cfg["book_target_once_per_line"] = bool(cfg["book_target_once_per_line"])
    cfg["trade_once_per_line"] = bool(cfg["trade_once_per_line"])
    return cfg


class Run:
    """One replay day. Targets use the opposing S/R line, with one-strike weak-event extensions."""

    def __init__(self, start: int, cfg: dict, expiry_close: float | None, level_step: int, index: bool = True, desk=None):
        self.start, self.cfg, self.level_step = start, cfg, level_step
        self.first, self.until = second_of(start, cfg["from_time"]), second_of(start, cfg["to_time"])
        self.trades: list[dict] = []
        self.trade: dict | None = None
        self.last: tuple[int, float] | None = None
        self.seconds = 0
        self.levels: list = []
        self.at = -1
        self.strike_step = 0.0
        self.memory = accuracy.Memory()
        self.booked_targets: set[tuple[str, float]] = set()
        self.traded_lines: set[tuple[str, float]] = set()
        self.pending: dict | None = None
        self.previous_events: dict[str, tuple[float, str, float | None]] = {}
        self.shrunk: dict[str, str] = {}
        self.signal, self.reason = "NONE", "waiting for both S/R levels"

    def ms(self, second: int) -> int:
        return self.start + second * 1000

    def _result(self, trade: dict, second: int, price: float, result: str) -> dict:
        points = round((price - trade["entry"]) * (1 if trade["action"] == "BUY" else -1), 2)
        return {k: v for k, v in trade.items() if k != "line_key"} | {"exit_time": self.ms(second), "exit": price, "result": result,
                "points": points, "pct": round(points / trade["entry"] * 100, 3),
                "best": trade["best"], "worst": trade["worst"]}

    def _close(self, second: int, price: float, result: str) -> None:
        if self.trade:
            self.trades.append(self._result(self.trade, second, price, result))
            self.trade = None

    def _facts(self, snap: dict, action: str, reason: str) -> dict:
        s = snap["support"]["events"][0]
        r = snap["resistance"]["events"][0]
        own = snap["support"] if action == "BUY" else snap["resistance"]
        return {"action": action, "line": own["strike"], "kind": "level",
                "support": {"state": s["state"], "origin": s.get("origin")},
                "resistance": {"state": r["state"], "origin": r.get("origin")},
                "signal_reason": reason}

    def _open(self, second: int, price: float, snap: dict, action: str, reason: str) -> bool:
        own = snap["support"] if action == "BUY" else snap["resistance"]
        line_key = ("S" if action == "BUY" else "R", round(float(own["strike"]), 2))
        if self.cfg["trade_once_per_line"] and line_key in self.traded_lines:
            return False
        way = 1 if action == "BUY" else -1
        target_points, stop_points = self.cfg["target_points"], self.cfg["stop_points"]
        target = round(price + way * target_points, 2) if target_points else self._note_target(snap, action, price)
        if target is None or (self.cfg["min_target_points"] and (target - price) * way <= self.cfg["min_target_points"]):
            return False
        target_open = target is not None and not (self.cfg["book_target_once_per_line"] and line_key in self.booked_targets)
        self.trade = self._facts(snap, action, reason) | {
            "line_key": line_key,
            "entry_time": self.ms(second), "entry": price,
            "target": target if target_open else None,
            "stop": round(price - way * stop_points, 2) if stop_points else None,
            "best": 0.0, "worst": 0.0,
        }
        self.traded_lines.add(line_key)
        return True

    def _smaller_move(self, snap: dict) -> None:
        """Remember a WTT/WTB line that moved closer to its S/R level, as in the existing algo."""
        for side_name in ("support", "resistance"):
            side = snap[side_name]
            event = side["events"][0]
            state, challenger = event["state"], event.get("challenger")
            previous = self.previous_events.get(side_name)
            if state not in ("WTT", "WTB") or challenger is None:
                self.shrunk.pop(side_name, None)
            elif previous and previous[2] is not None and previous[:2] == (float(side["strike"]), state):
                if abs(float(challenger) - float(side["strike"])) < abs(float(previous[2]) - float(side["strike"])):
                    self.shrunk[side_name] = state
                if event.get("trend") == "rising":
                    self.shrunk.pop(side_name, None)
            elif previous:
                self.shrunk.pop(side_name, None)
            self.previous_events[side_name] = (float(side["strike"]), state, float(challenger) if challenger is not None else None)

    def _note_target(self, snap: dict, action: str, entry: float) -> float | None:
        """Target the opposing line in the user's note, with a one-strike extension for WTT / WTB."""
        support, resistance = snap["support"], snap["resistance"]
        se, re = support["events"][0], resistance["events"][0]
        if action == "BUY":
            target = float(resistance["strike"])
            if re["state"] == "WTT" and re.get("origin") != "TOP":
                if se["state"] == "WTT" and re.get("origin") == "BOTTOM" and re.get("challenger") is not None:
                    target = float(re["challenger"])
                elif self.strike_step > 0:
                    target += self.strike_step
        else:
            target = float(support["strike"])
            if se["state"] == "WTB" and se.get("origin") != "BOTTOM":
                if re["state"] == "WTB" and se.get("origin") == "TOP" and se.get("challenger") is not None:
                    target = float(se["challenger"])
                elif self.strike_step > 0:
                    target -= self.strike_step
        return round(target, 2) if (target - entry) * (1 if action == "BUY" else -1) > 0 else None

    def feed(self, prices, levels: list) -> None:
        self.levels += levels
        for second, raw_price in enumerate(prices, self.seconds):
            price = round(float(raw_price), 2)
            if price != price:
                continue
            previous = self.last[1] if self.last else None
            self.last = (second, price)

            if self.trade:
                way = 1 if self.trade["action"] == "BUY" else -1
                move = round((price - self.trade["entry"]) * way, 2)
                self.trade["best"] = max(self.trade["best"], move)
                self.trade["worst"] = min(self.trade["worst"], move)
                if self.trade["target"] is not None and (price - self.trade["target"]) * way >= 0:
                    if self.cfg["book_target_once_per_line"]:
                        self.booked_targets.add(self.trade["line_key"])
                    self._close(second, price, "TARGET")
                elif self.trade["stop"] is not None and move <= -self.cfg["stop_points"]:
                    self._close(second, price, "STOP")

            i = min(second // self.level_step, len(self.levels) - 1)
            if i != self.at:
                self.at = i
                snap = accuracy_snap(self.levels[i], self.cfg["rise"])
                if snap:
                    self._smaller_move(snap)
                    if self.cfg["use_game"]:
                        decision, why = accuracy.decide(snap, self.memory)
                    else:
                        number = accuracy.scenario(snap)
                        decision = next((way for _, (n, way) in accuracy.SCENARIOS.items() if n == number), "NONE")
                        why = f"{number}: {accuracy.NAMES[number]}" if number is not None else "no support or resistance yet"
                    self.signal, self.reason = decision, why
                    active = decision if decision in ("BUY", "SELL") else None
                    smaller_exit = False
                    if self.trade and self.cfg["exit_on_smaller_move"]:
                        weak_state = "WTT" if self.trade["action"] == "BUY" else "WTB"
                        if weak_state in self.shrunk.values():
                            self._close(second, price, "SMALLER MOVE")
                            smaller_exit = True
                    if self.trade and self.cfg["exit_on_signal"] and active != self.trade["action"]:
                        self._close(second, price, "EVENT")
                    waiting_smaller = self.cfg["exit_on_smaller_move"] and active and ("WTT" if active == "BUY" else "WTB") in self.shrunk
                    in_window = self.first <= second < self.until
                    if not self.trade and active and in_window and not smaller_exit and not waiting_smaller:
                        if self.cfg["wait_minutes"]:
                            if not self.pending or self.pending["action"] != active:
                                self.pending = {"action": active, "since": second, "snap": snap, "reason": why}
                            else:
                                self.pending.update(snap=snap, reason=why)
                        else:
                            self.pending = None
                            self._open(second, price, snap, active, why)
                    elif not active or waiting_smaller or not in_window:
                        self.pending = None

            if not self.trade and self.first <= second < self.until and self.pending and self.signal == self.pending["action"] and second - self.pending["since"] >= self.cfg["wait_minutes"] * 60:
                pending, self.pending = self.pending, None
                self._open(second, price, pending["snap"], pending["action"], pending["reason"])
            self.last = (second, price)
        self.seconds += len(prices)

    def finish(self, keep_open: bool = False) -> None:
        if self.trade and self.last and not keep_open:
            self._close(*self.last, "DAY END")

    def view(self) -> dict:
        return {"trades": list(self.trades), "notes": [], "summary": summary(self.trades),
                "open": self._result(self.trade, *self.last, "OPEN") if self.trade and self.last else None,
                "orders": [], "at": self.ms(self.last[0]) if self.last else None,
                "signal": self.signal, "signal_reason": self.reason}


def accuracy_snap(levels: dict | None, rise: int) -> dict | None:
    from .expiry_lines import game_snap
    return game_snap(levels, rise)


def summary(trades: list[dict]) -> dict:
    return trade_summary(trades)
