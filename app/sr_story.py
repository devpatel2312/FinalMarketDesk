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
        path.append({"state": e["state_code"], "label": info["label"], "token": info["token"], "icon": info["icon"],
                     "score": info["score"], "strike": e.get("strike"), "level": e.get("level") or 0,
                     "start": e["ts"], "end": None, "kind": e["kind"]})
    for i, p in enumerate(path):
        p["end"] = path[i + 1]["start"] if i + 1 < len(path) else max(end_ts, p["start"])
        p["duration_s"] = round((p["end"] - p["start"]) / 1000)
    return path


def counters(events: list[dict], paths: dict[str, list[dict]], end_ts: int) -> dict:
    out = {"blood_bath_level": 0, "rally_level": 0, "shifts": {"S": 0, "R": 0}, "flips": {"S": 0, "R": 0},
           "time_in_state": {}, "confusion_minutes": 0.0}
    for side in ("S", "R"):
        last_dir = None
        for e in events:
            if e["side"] != side:
                continue
            if e["kind"] in ("LEADER_CHANGE", "RETAKE"):
                out["shifts"][side] += 1
            if e["kind"] == "LEAN_CHANGE" and e.get("lean") in ("WTT", "WTB"):
                if last_dir and e["lean"] != last_dir:
                    out["flips"][side] += 1
                last_dir = e["lean"]
            code = e.get("state_code") or ""
            if code in ("S_BLOOD_BATH", "S_BLOOD_BATH_X"):
                out["blood_bath_level"] = max(out["blood_bath_level"], e.get("level") or 1)
            if code in ("S_SHIFT_UP", "S_RALLY_X"):
                out["rally_level"] = max(out["rally_level"], e.get("level") or 1)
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
    """e.g. 'Support WTB at 10:05, moved down 2 strikes to 23,800 at 10:40 (blood bath),
    WTB again at 23,700 at 10:55 (extreme blood bath, level 2)'."""
    sentences = []
    for side, name in (("S", "Support"), ("R", "Resistance")):
        parts, prev_strike, prev_state = [], None, None
        for e in events:
            if e["side"] != side or e["kind"] not in STATE_KINDS:
                continue
            st, t, k, lvl = e.get("state_code"), hhmm(e["ts"]), e.get("strike"), e.get("level") or 0
            if e["kind"] == "BASELINE":
                prev_strike, prev_state = k, st
                continue
            if st == prev_state and k == prev_strike:
                continue
            if e["kind"] in ("LEADER_CHANGE", "RETAKE") and prev_strike is not None and k is not None:
                n = round(abs(k - prev_strike) / step) if step else 0
                way = "up" if k > prev_strike else "down"
                what = {"S_SHIFT_UP": "rally", "S_BLOOD_BATH": "blood bath", "R_SHIFT_UP": "breakout",
                        "R_SHIFT_DOWN": "cap down"}.get(st, "")
                parts.append(f"moved {way} {n} strike{'s' if n != 1 else ''} to {_fmt_k(k)} at {t}"
                             + (f" ({what})" if what else ""))
            elif st and st.endswith("_X"):
                lean = "WTB" if st in ("S_BLOOD_BATH_X", "R_CAP_DOWN_X") else "WTT"
                strike = e.get("down_strike") if lean == "WTB" else e.get("up_strike")
                parts.append(f"{lean} again at {_fmt_k(strike)} at {t} ({STATES[st][1].lower()}, level {lvl})")
            elif st in ("S_RECOVERY", "R_RECOVERY"):
                parts.append(f"recovered (WTT) at {t}")
            elif st in ("S_RELAPSE", "R_RELAPSE"):
                parts.append(f"relapsed (WTB) at {t}")
            elif st in ("S_WTB", "R_WTB"):
                parts.append(f"WTB at {t} ({_fmt_k(e.get('down_strike'))} at {e.get('down_pct') or 0:.0f}%)")
            elif st in ("S_WTT", "R_WTT"):
                parts.append(f"WTT at {t} ({_fmt_k(e.get('up_strike'))} at {e.get('up_pct') or 0:.0f}%)")
            elif st in ("S_BOTH", "R_BOTH"):
                parts.append(f"contested at {t}")
            elif st in ("S_STRONG", "R_STRONG"):
                parts.append(f"strong again at {t}")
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
