/** A running algo test: the server answers the moment something changed, and only with what changed (app/algo_test.py). */
import { useEffect, useState } from "react";
import type { AlgoNote, AlgoOrder, AlgoTrade } from "./algo";
import { api, ApiError } from "./api";

export interface AlgoSummary { trades: number; wins: number; losses: number; win_pct: number | null; points: number; average: number | null; target: number; stop: number; event: number; trail?: number; smaller?: number; day_end: number;
  /** sum of the trades' % */
  pct: number;
  /** the options of all trades, one lot each */
  option: { trades: number; wins: number; losses: number; average_pct: number; money: number } | null }
export interface AlgoDay {
  /** TrueData: no ticks that day, the price comes from minute bars */
  minute_prices?: boolean;
  date: string; state: "waiting" | "loading" | "testing" | "live" | "done" | "stopped" | "error"; error?: string; progress?: [number, number]; expiry?: string; complete?: boolean;
  /** seconds left out because the index price was wrong (app/price_check.py) */
  ignored?: number;
  /** closed trades; `open` is the running one with its profit or loss at `at`, the moment the test has reached */
  trades?: AlgoTrade[]; open?: AlgoTrade | null; at?: number | null; notes?: AlgoNote[]; orders?: AlgoOrder[]; summary?: AlgoSummary; last_expiry?: { expiry: string; close: number };
}
export interface AlgoRun { id: string; v: number; symbol: string; name: string; state: "running" | "done" | "stopped"; total: AlgoSummary; days: AlgoDay[] }

/** The run with the news in it. Days that did not change stay the same object, so they are not drawn again. */
export function mergeRun(old: AlgoRun | null, news: AlgoRun): AlgoRun {
  if (!old || old.id !== news.id) return news;
  if (news.v < old.v) return old;                       // an answer that was overtaken
  const by = new Map(news.days.map((d) => [d.date, d]));
  return { ...news, days: old.days.map((d) => (by.has(d.date) ? { ...d, ...by.get(d.date) } : d)) };
}

const MIN_GAP_MS = 120;                                 // at most about 8 updates a second
const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Follows a run from its first answer until it ends. */
export function useAlgoRun(first: AlgoRun | null, base = "/api/algo"): { run: AlgoRun | null; error: string | null } {
  const [run, setRun] = useState<AlgoRun | null>(first);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setRun(first); setError(null);
    if (!first) return;
    const stop = new AbortController();
    void (async () => {
      let now: AlgoRun = first;
      while (!stop.signal.aborted && now.state === "running") {
        const t = performance.now();
        try {
          const news = await api<AlgoRun>(`${base}/run/${first.id}?since=${now.v}`, { signal: stop.signal });
          if (stop.signal.aborted) return;
          now = mergeRun(now, news);
          setRun(now); setError(null);
        } catch (e) {
          if (stop.signal.aborted) return;
          setError(e instanceof Error ? e.message : "The connection was lost.");
          if (e instanceof ApiError && e.status === 404) return;
          await pause(2_000);
        }
        await pause(Math.max(0, MIN_GAP_MS - (performance.now() - t)));
      }
    })();
    return () => stop.abort();
  }, [first, base]);
  return { run, error };
}
