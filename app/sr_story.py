"""S/R Story: state path, counters, strike steps and the verdict sentence, built from one day's
sr_events + sr_samples (pure; also used for any past recorded day)."""
from __future__ import annotations

from datetime import datetime

from .settings import IST
from .sr_states import STATES, state_info

STATE_KINDS = ("BASELINE", "LEADER_CHANGE", "RETAKE", "LEAN_CHANGE")


def hhmm(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, IST).strftime("%H:%M")


def _fmt_k(k) -> str:
    if k is None:
        return "—"
    return f"{k:,.0f}" if float(k).is_integer() else f"{k:,.2f}"


def state_path(events: list[dict], side: str, end_ts: int) -> list[dict]:
    path: list[dict] = []
    for e in events:
        if e["side"] != side or e["kind"] not in STATE_KINDS or e.get("state_code") not in STATES:
            continue
        if path and path[-1]["state"] == e["state_code"] and path[-1]["strike"] == e.get("strike") \
                and path[-1]["level"] == (e.get("level") or 0):
            continue
        info = state_info(e["state_code"])
        path.append({"state": e["state_code"], "label": info["label"], "score": info["score"], "strike": e.get("strike"), "level": e.get("level") or 0,
                     "start": e["ts"], "end": None, "kind": e["kind"]})
    for i, p in enumerate(path):
        p["end"] = path[i + 1]["start"] if i + 1 < len(path) else max(end_ts, p["start"])
        p["duration_s"] = round((p["end"] - p["start"]) / 1000)
    return path


def counters(events: list[dict], paths: dict[str, list[dict]], end_ts: int) -> dict:
    out = {"shifts_up": {"S": 0, "R": 0}, "shifts_down": {"S": 0, "R": 0}, "flips": {"S": 0, "R": 0},
           "time_in_state": {}, "confusion_minutes": 0.0}
    for side in ("S", "R"):
        last_dir = None
        for e in events:
            if e["side"] != side:
                continue
            if e["kind"] in ("LEADER_CHANGE", "RETAKE"):
                code = e.get("state_code") or ""
                if code.endswith("SHIFT_UP"):
                    out["shifts_up"][side] += 1
                elif code.endswith("SHIFT_DOWN"):
                    out["shifts_down"][side] += 1
            if e["kind"] == "LEAN_CHANGE" and e.get("lean") in ("WTT", "WTB"):
                if last_dir and e["lean"] != last_dir:
                    out["flips"][side] += 1
                last_dir = e["lean"]
        for p in paths.get(side, []):
            out["time_in_state"][p["state"]] = out["time_in_state"].get(p["state"], 0) + p["duration_s"]
    start = None
    for e in events:
        if e["kind"] == "CONFUSION_START":
            start = e.get("down_strike") or e["ts"]
        elif e["kind"] == "CONFUSION_END" and start is not None:
            out["confusion_minutes"] += (e["ts"] - start) / 60_000
            start = None
    if start is not None:
        out["confusion_minutes"] += (end_ts - start) / 60_000
    out["confusion_minutes"] = round(out["confusion_minutes"], 1)
    return out


def strike_steps(events: list[dict], side: str) -> list[list]:
    steps, last = [], None
    for e in events:
        if e["side"] == side and e["kind"] in STATE_KINDS and e.get("strike") is not None and e["strike"] != last:
            steps.append([e["ts"], e["strike"]])
            last = e["strike"]
    return steps


def verdict(events: list[dict], step: float | None) -> str:
    """e.g. 'Support WTB at 10:05 (23,750 at 82%), moved down 2 strikes to 23,800 at 10:40
    (top to bottom), WTB again at 10:55 (23,700 at 79%)'."""
    sentences = []
    for side, name in (("S", "Support"), ("R", "Resistance")):
        parts, prev_strike, prev_state = [], None, None
        for e in events:
            if e["side"] != side or e["kind"] not in STATE_KINDS:
                continue
            st, t, k = e.get("state_code") or "", hhmm(e["ts"]), e.get("strike")
            if e["kind"] == "BASELINE":
                prev_strike, prev_state = k, st
                continue
            if st == prev_state and k == prev_strike:
                continue
            if e["kind"] in ("LEADER_CHANGE", "RETAKE") and prev_strike is not None and k is not None:
                n = round(abs(k - prev_strike) / step) if step else 0
                up = k > prev_strike
                parts.append(f"moved {'up' if up else 'down'} {n} strike{'s' if n != 1 else ''} to {_fmt_k(k)} at {t} "
                             f"({'bottom to top' if up else 'top to bottom'})")
            elif st.endswith("_WTT"):
                again = " again" if st.endswith("SHIFT_UP_WTT") else ""
                parts.append(f"WTT{again} at {t} ({_fmt_k(e.get('up_strike'))} at {e.get('up_pct') or 0:.0f}%)")
            elif st.endswith("_WTB"):
                again = " again" if st.endswith("SHIFT_DOWN_WTB") else ""
                parts.append(f"WTB{again} at {t} ({_fmt_k(e.get('down_strike'))} at {e.get('down_pct') or 0:.0f}%)")
            elif st.endswith("_STRONG"):
                parts.append(f"strong at {t}")
            prev_strike, prev_state = k, st
        if parts:
            sentences.append(f"{name} " + ", ".join(parts[-6:]))
        else:
            base = next((e for e in events if e["side"] == side and e["kind"] == "BASELINE"), None)
            if base and base.get("state_code") in STATES:
                sentences.append(f"{name} held at {_fmt_k(base.get('strike'))} "
                                 f"({STATES[base['state_code']][1].lower()})")
    return (". ".join(sentences) + ".") if sentences else "No support/resistance data recorded for this day."


def build_story(events: list[dict], samples: list[dict], end_ts: int, step: float | None) -> dict:
    events = sorted(events, key=lambda e: e["ts"])
    paths = {s: state_path(events, s, end_ts) for s in ("S", "R")}
    return {
        "state_path": paths,
        "events": events,
        "samples": {s: [x for x in samples if x["side"] == s] for s in ("S", "R")},
        "strike_steps": {s: strike_steps(events, s) for s in ("S", "R")},
        "price": [[x["ts"], x["price"]] for x in samples if x["side"] == "S" and x.get("price") is not None],
        "counters": counters(events, paths, end_ts),
        "verdict": verdict(events, step),
    }
