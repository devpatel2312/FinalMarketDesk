// WebSocket client for /api/orderflow/stream/{symbol}: binary JSON frames, auto-reconnect with
// backoff, ping for latency. One instance per open chart.
import type { ServerMsg } from "./types";

export type SockState = "connecting" | "open" | "reconnecting" | "closed";

export class OrderFlowSocket {
  private ws: WebSocket | null = null;
  private attempt = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private ping: ReturnType<typeof setInterval> | null = null;
  private closed = false;
  private dec = new TextDecoder();
  rttMs: number | null = null;

  constructor(private symbol: string, private mode: "live" | "replay", private tf: string,
              private onMsg: (m: ServerMsg) => void, private onState: (s: SockState) => void) {}

  url(): string {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    return `${proto}://${location.host}/api/orderflow/stream/${encodeURIComponent(this.symbol)}?mode=${this.mode}&tf=${this.tf}`;
  }

  connect(): void {
    this.closed = false;
    this.onState(this.attempt ? "reconnecting" : "connecting");
    const ws = new WebSocket(this.url());
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => {
      this.attempt = 0;
      this.onState("open");
      this.ping = setInterval(() => this.send({ op: "ping", t: performance.now() }), 5000);
    };
    ws.onmessage = (e) => {
      const m = JSON.parse(typeof e.data === "string" ? e.data : this.dec.decode(e.data)) as ServerMsg;
      if (m.type === "pong") { this.rttMs = performance.now() - m.t; return; }
      this.onMsg(m);
    };
    ws.onclose = () => {
      if (this.ping) clearInterval(this.ping);
      this.ping = null;
      if (this.closed) { this.onState("closed"); return; }
      const delay = Math.min(30_000, 500 * 2 ** this.attempt++) * (0.8 + Math.random() * 0.4);
      this.onState("reconnecting");
      this.timer = setTimeout(() => this.connect(), delay);
    };
  }

  send(o: object): void {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(o));
  }

  setTf(tf: string): void { this.tf = tf; this.send({ op: "tf", tf }); }

  close(): void {
    this.closed = true;
    if (this.timer) clearTimeout(this.timer);
    if (this.ping) clearInterval(this.ping);
    this.ws?.close();
  }
}
