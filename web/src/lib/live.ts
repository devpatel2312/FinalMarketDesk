/** WS /live client: ref-counted subscriptions, auto-reconnect with backoff, and batched
 *  delivery - incoming frames are queued and handed to listeners at most 20x per second. */
import { useEffect, useRef } from "react";
import { useConn } from "./store";

type Channel = "tick" | "candle" | "depth" | "chain" | "sr";
type Listener = (payload: any, key: string) => void;

const FLUSH_MS = 50;              // 20 updates / second max
const POLL_AFTER_MS = 3000;       // fall back to polling when disconnected this long

class LiveSocket {
  ws: WebSocket | null = null;
  refs = new Map<string, number>();                   // "channel|key" -> refcount
  listeners = new Map<string, Set<Listener>>();
  queue: any[] = [];
  backoff = 500;
  downSince = 0;
  timer: number | null = null;

  connect() {
    const url = `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live`;
    const ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => {
      this.backoff = 500; this.downSince = 0;
      useConn.getState().set({ state: "open", polling: false });
      const by: Record<string, string[]> = {};
      for (const k of this.refs.keys()) { const [c, ...rest] = k.split("|"); (by[c] ||= []).push(rest.join("|")); }
      for (const [c, keys] of Object.entries(by)) this.send({ op: "sub", channel: c, keys });
    };
    ws.onmessage = (e) => {
      const text = typeof e.data === "string" ? e.data : new TextDecoder().decode(e.data);
      this.queue.push(JSON.parse(text));
      useConn.getState().lastMsg = Date.now();
    };
    ws.onclose = (e) => {
      this.ws = null;
      if (e.code === 4401) window.dispatchEvent(new CustomEvent("auth-required"));
      if (!this.downSince) this.downSince = Date.now();
      useConn.getState().set({ state: "reconnecting" });
      setTimeout(() => this.connect(), this.backoff);
      this.backoff = Math.min(this.backoff * 2, 15_000);
    };
    if (this.timer === null) this.timer = window.setInterval(() => this.flush(), FLUSH_MS);
  }

  flush() {
    if (this.downSince && Date.now() - this.downSince > POLL_AFTER_MS && !useConn.getState().polling)
      useConn.getState().set({ polling: true });
    if (!this.queue.length) return;
    const frames = this.queue; this.queue = [];
    // coalesce: for each channel/key keep frames in order (diffs must all apply)
    for (const f of frames) {
      for (const ch of ["tick", "candle", "depth", "chain", "sr"] as Channel[]) {
        const m = f[ch];
        if (!m) continue;
        for (const [k, v] of Object.entries(m)) this.listeners.get(`${ch}|${k}`)?.forEach((l) => l(v, k));
      }
    }
  }

  send(m: any) { if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(m)); }

  sub(ch: Channel, key: string, l: Listener): () => void {
    const id = `${ch}|${key}`;
    const n = (this.refs.get(id) ?? 0) + 1;
    this.refs.set(id, n);
    if (!this.listeners.has(id)) this.listeners.set(id, new Set());
    this.listeners.get(id)!.add(l);
    if (n === 1) this.send({ op: "sub", channel: ch, keys: [key] });
    else if (ch === "chain") this.send({ op: "sub", channel: ch, keys: [key] }); // ask for a fresh full frame
    return () => {
      this.listeners.get(id)?.delete(l);
      const left = (this.refs.get(id) ?? 1) - 1;
      if (left <= 0) { this.refs.delete(id); this.listeners.delete(id); this.send({ op: "unsub", channel: ch, keys: [key] }); }
      else this.refs.set(id, left);
    };
  }
}

export const live = new LiveSocket();

/** Subscribe to one live channel/key for the component's lifetime. */
export function useLive(ch: Channel, key: string | null | undefined, onData: Listener) {
  const ref = useRef(onData);
  ref.current = onData;
  useEffect(() => {
    if (!key) return;
    return live.sub(ch, key, (v, k) => ref.current(v, k));
  }, [ch, key]);
}
