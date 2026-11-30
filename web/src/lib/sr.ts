/** S/R engine data: REST snapshot + live 'sr' pushes + optional browser notifications. */
import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, qs } from "./api";
import { useLive } from "./live";

export interface SRState { code: string; score: number; label: string; token: string; icon: string }
export interface Challenger { strike: number; pct: number; trend: "rising" | "falling" | "flat"; side: "up" | "down" }
export interface SRSide {
  side: "S" | "R"; strike: number; leader_metric: "oi" | "volume" | "oi+vol";
  /** SR_SPEC section 1: the ONLY label and value to display; `other` is for hover tooltips only */
  label: "OI" | "VOL" | "OI+VOL"; value: number; other: { label: string; value: number };
  oi: number; volume: number; pct_oi: number; pct_vol: number;
  leader_pct: number; state: SRState; level: number; lean: "WTT" | "WTB" | "BOTH" | "STRONG";
  up_strike: number | null; up_pct: number; down_strike: number | null; down_pct: number;
  challengers: Challenger[]; settling: boolean; pending: number | null; distance: number | null;
}
export interface SRCurrent {
  symbol: string; expiry: string; basis: string; price: number | null; atm: number | null;
  support: SRSide | null; resistance: SRSide | null;
  overall_bias: { total: number; label: string; token: string; icon: string; override: string | null };
  confusion: { active: boolean; minutes: number; tier: string | null; mode: string };
  config: { threshold: number; depth: number; settle_s: number };
  alerts: { ts: number; kind: string; text: string }[];
}

const NOTIFY_KEY = "sr-notify";

export function notificationsOn(): boolean {
  return typeof Notification !== "undefined" && Notification.permission === "granted" && localStorage.getItem(NOTIFY_KEY) === "1";
}

export async function enableNotifications(): Promise<boolean> {
  if (typeof Notification === "undefined") return false;
  const p = Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
  if (p === "granted") localStorage.setItem(NOTIFY_KEY, "1");
  return p === "granted";
}

export function disableNotifications() { localStorage.setItem(NOTIFY_KEY, "0"); }

export function useSR(symbol: string, expiry: string, basis: string, enabled = true) {
  const key = symbol && expiry ? `${symbol}|${expiry}|${basis}` : null;
  const q = useQuery({
    queryKey: ["sr", key], enabled: enabled && !!key, refetchInterval: 10_000, retry: 2,
    queryFn: () => api<SRCurrent>(`/api/sr/current?${qs({ symbol, expiry, basis })}`),
  });
  const [live, setLive] = useState<SRCurrent | null>(null);
  const seen = useRef<number>(Date.now());
  useEffect(() => { setLive(null); }, [key]);
  useLive("sr", enabled ? key : null, useCallback((p: SRCurrent) => setLive(p), []));
  const data = live && q.data ? (live.alerts.length >= (q.data.alerts?.length ?? 0) ? live : q.data) : live ?? q.data ?? null;

  // browser notifications for new alert events
  useEffect(() => {
    if (!data?.alerts?.length || !notificationsOn()) return;
    for (const a of data.alerts) {
      if (a.ts > seen.current) new Notification("S/R alert", { body: a.text, tag: `${key}-${a.ts}` });
    }
    seen.current = Math.max(seen.current, ...data.alerts.map((a) => a.ts));
  }, [data, key]);
  return { data, error: q.error, isLoading: q.isLoading && !live };
}

/** USE_MOCK scenario player: every support and resistance state in turn (SR_SPEC section 2). */
export interface SRScenario extends SRCurrent {
  scenario: { step: number; steps: number; title: string; expect: { support: string; resistance: string }; next_in: number; step_seconds: number };
}

export function useSRScenario(enabled: boolean) {
  return useQuery({
    queryKey: ["sr-scenario"], enabled, refetchInterval: enabled ? 1000 : false, retry: false,
    queryFn: () => api<SRScenario>("/api/sr/scenario"),
  });
}

export async function restartSRScenario() {
  await api("/api/sr/scenario/restart", { method: "POST", body: "{}" });
}

/** One row of sr_events (docs/SR_SPEC.md section 3). */
export interface SREvent {
  ts: number; side: "S" | "R" | "B"; kind: string; strike: number | null; metric_used: string;
  oi: number; volume: number; pct_oi: number; pct_vol: number; state_code: string; lean: string;
  up_strike: number | null; up_pct: number | null; down_strike: number | null; down_pct: number | null;
  price: number | null; reason: string; flags: number;
}

export interface SRPathItem { state: string; label: string; score: number; strike: number | null; start: number; end: number; duration_s: number; kind: string }

export interface SRStory {
  symbol: string; expiry: string; date: string; threshold: number; verdict: string; scenario?: boolean;
  state_path: Record<"S" | "R", SRPathItem[]>;
  events: SREvent[];
  samples: Record<"S" | "R", { ts: number; leader_strike: number; leader_pct: number; c1_strike: number | null; c1_pct: number | null; c2_strike: number | null; c2_pct: number | null; price: number | null }[]>;
  strike_steps: Record<"S" | "R", [number, number][]>;
  price: [number, number][];
  counters: { shifts_up: Record<"S" | "R", number>; shifts_down: Record<"S" | "R", number>; flips: Record<"S" | "R", number>; time_in_state: Record<string, number>; confusion_minutes: number };
}

/** Story for the drawer: live symbol/expiry/date, or the USE_MOCK scenario player. */
export function useSRStory(symbol: string, expiry: string, date: string | null, open: boolean, scenario = false) {
  return useQuery({
    queryKey: ["sr-story", scenario ? "SCENARIO" : symbol, scenario ? "demo" : expiry, scenario ? null : date],
    enabled: open && (scenario || (!!symbol && !!expiry)),
    refetchInterval: open ? (scenario ? 2_000 : 15_000) : false,
    queryFn: () => api<SRStory>(scenario ? "/api/sr/scenario/story" : `/api/sr/story?${qs({ symbol, expiry, date })}`),
  });
}

export function fmtDur(s: number): string {
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m` : `${Math.floor(m / 60)}h ${m % 60}m`;
}
