import { QueryClient, useQuery } from "@tanstack/react-query";
import { useConn } from "./store";

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export async function api<T = any>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(path, { credentials: "same-origin", ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) } });
  if (r.status === 401) window.dispatchEvent(new CustomEvent("auth-required"));
  if (!r.ok) {
    let msg = r.statusText;
    try { msg = (await r.json()).detail ?? msg; } catch { /* not json */ }
    throw new ApiError(r.status, typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return r.json();
}

export const qs = (o: Record<string, any>) =>
  new URLSearchParams(Object.entries(o).filter(([, v]) => v !== undefined && v !== null && v !== "").map(([k, v]) => [k, String(v)])).toString();

export const queryClient = new QueryClient({
  defaultOptions: { queries: { staleTime: 5_000, retry: 1, refetchOnWindowFocus: false } },
});

/** Live-ish queries: refetch every 30 s while the socket is down (automatic fallback). */
export function usePollingInterval(ms = 30_000): number | false {
  const polling = useConn((c) => c.polling);
  return polling ? ms : false;
}

export function useConfig() {
  return useQuery({ queryKey: ["config"], queryFn: () => api("/api/config"), staleTime: Infinity });
}

export function useMarket() {
  return useQuery({ queryKey: ["market"], queryFn: () => api("/api/market"), refetchInterval: 5_000 });
}

export function useStatus(refetch = 5_000) {
  return useQuery({ queryKey: ["status"], queryFn: () => api("/api/status"), refetchInterval: refetch });
}

export function useExpiries(symbol: string, date?: string) {
  return useQuery({ queryKey: ["expiries", symbol, date], queryFn: () => api<string[]>(`/api/expiries?${qs({ symbol, date })}`),
    enabled: !!symbol, staleTime: 60_000 });
}

/** Large payloads (history, candles) are fetched + parsed in a Web Worker. */
let worker: Worker | null = null;
let seq = 0;
const pending = new Map<number, { res: (v: any) => void; rej: (e: any) => void }>();

export function fetchInWorker<T = any>(url: string): Promise<T> {
  if (typeof Worker === "undefined") return api<T>(url);
  if (!worker) {
    worker = new Worker(new URL("./decode.worker.ts", import.meta.url), { type: "module" });
    worker.onmessage = (e: MessageEvent) => {
      const p = pending.get(e.data.id);
      if (!p) return;
      pending.delete(e.data.id);
      e.data.error ? p.rej(new ApiError(e.data.status ?? 0, e.data.error)) : p.res(e.data.data);
    };
  }
  const id = ++seq;
  return new Promise<T>((res, rej) => { pending.set(id, { res, rej }); worker!.postMessage({ id, url: new URL(url, location.href).href }); });
}
