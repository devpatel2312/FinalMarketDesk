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
    enabled: !!symbol, staleTime: 60_000,
    // The app can open before Nubra has finished loading its contract master. Keep retrying
    // the empty/not-ready response, then stop polling as soon as expiries are available.
    refetchInterval: (q) => q.state.data?.length ? false : 5_000 });
}


