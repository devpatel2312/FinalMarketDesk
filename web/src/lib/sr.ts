/** S/R engine data: REST snapshot + live 'sr' pushes + optional browser notifications. */
import { useQuery } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { useReplay } from "../replay/replay";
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
  /** the state as the events list has it, per "previous strike must rise" value; pct is the current one */
  events?: SRNow[];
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

/** One support / resistance event (app/sr_events.py); names and signals are in srEvents.ts. */
export interface SREvent {
  ts: number; side: "S" | "R"; strike: number; state: "SHIFT" | "STRONG" | "WTT" | "WTB";
  /** where the level came from: a higher strike (TOP), a lower one (BOTTOM), or it has not moved */
  origin: "TOP" | "BOTTOM" | null; prev: number | null;
  /** WTT / WTB: that strike; SHIFT: the previous strike; STRONG: the closest strike */
  challenger: number | null; pct: number | null; metric: "oi" | "volume" | "either";
  /** the "previous strike must rise" values this row belongs to; null = all */
  rises: number[] | null;
}
/** moving: the level is at a new strike but not long enough to be listed. */
export type SRNow = Pick<SREvent, "state" | "origin" | "prev" | "challenger" | "pct" | "metric" | "rises"> & { moving: boolean };
export interface SREvents {
  events: SREvent[];
  /** loading of the part before the chain was opened */
  /** the open of the session the rows are of */
  day_start?: number | null;
  history?: { state: "running" | "done" | "error"; error: string | null } | null;
}

/** The day's changes for the drawer (from the market open until now, or until the replayed moment). */
export function useSREvents(symbol: string, expiry: string, open: boolean) {
  const rp = useReplay();
  return useQuery({
    queryKey: ["sr-events", symbol, expiry, rp?.key, rp?.t], enabled: open && !!symbol && !!expiry,
    refetchInterval: (q) => (!open ? false : q.state.data?.history?.state === "running" ? 1_000 : rp ? false : 5_000), placeholderData: (prev) => (rp ? prev : undefined),
    queryFn: () => api<SREvents>(rp ? `/api/replay/events?${rp.q()}` : `/api/sr/events?${qs({ symbol, expiry })}`),
  });
}
