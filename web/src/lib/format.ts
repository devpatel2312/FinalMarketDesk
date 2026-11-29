/** Indian digit grouping: 2,25,469 / 1,23,45,678.90 (lakh / crore). */
export function indian(n: number | null | undefined, decimals = 0): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  const neg = n < 0;
  const fixed = Math.abs(n).toFixed(decimals);
  const [int, frac] = fixed.split(".");
  let out: string;
  if (int.length <= 3) out = int;
  else {
    const last3 = int.slice(-3);
    const rest = int.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ",");
    out = `${rest},${last3}`;
  }
  return (neg ? "-" : "") + out + (frac ? `.${frac}` : "");
}

/** Compact Indian units: 1.25 Cr, 3.4 L, 12.5 K */
export function compactIndian(n: number | null | undefined): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  const a = Math.abs(n);
  const s = n < 0 ? "-" : "";
  if (a >= 1e7) return `${s}${(a / 1e7).toFixed(2)} Cr`;
  if (a >= 1e5) return `${s}${(a / 1e5).toFixed(2)} L`;
  if (a >= 1e3) return `${s}${(a / 1e3).toFixed(1)} K`;
  return `${s}${a.toFixed(0)}`;
}

export function pct(n: number | null | undefined, decimals = 2, sign = true): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  return `${sign && n > 0 ? "+" : ""}${n.toFixed(decimals)}%`;
}

export function signed(n: number | null | undefined, decimals = 2): string {
  if (n === null || n === undefined || !Number.isFinite(n)) return "—";
  return `${n > 0 ? "+" : ""}${indian(n, decimals)}`;
}

export function price(n: number | null | undefined, decimals = 2): string {
  return indian(n, decimals);
}

const timeFmts = new Map<string, Intl.DateTimeFormat>();
export function timeIST(ms: number, tz = "Asia/Kolkata", seconds = true): string {
  const k = `${tz}|${seconds}`;
  let f = timeFmts.get(k);
  if (!f) {
    f = new Intl.DateTimeFormat("en-IN", { timeZone: tz, hour: "2-digit", minute: "2-digit", second: seconds ? "2-digit" : undefined, hour12: false });
    timeFmts.set(k, f);
  }
  return f.format(new Date(ms));
}

export function duration(sec: number): string {
  if (sec <= 0) return "now";
  const d = Math.floor(sec / 86400), h = Math.floor((sec % 86400) / 3600), m = Math.floor((sec % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

export function bytes(n: number): string {
  if (!n) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(u.length - 1, Math.floor(Math.log(n) / Math.log(1024)));
  return `${(n / 1024 ** i).toFixed(i ? 1 : 0)} ${u[i]}`;
}
