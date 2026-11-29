/** Small dependency-free SVG line/bar chart for sheets (IV skew, PCR). */
export interface Series { name: string; color: string; points: [number, number | null][] }

export function MiniLine({ series, height = 220, xFmt = (x: number) => String(x), yFmt = (y: number) => y.toFixed(2), marker, hlines = [], yDomain, step = false }:
  { series: Series[]; height?: number; xFmt?: (x: number) => string; yFmt?: (y: number) => string; marker?: number | null;
    hlines?: { y: number; label: string; color: string }[]; yDomain?: [number, number]; step?: boolean }) {
  const W = 640, H = height, pad = { l: 52, r: 12, t: 12, b: 28 };
  const pts = series.flatMap((s) => s.points.filter((p) => p[1] !== null)) as [number, number][];
  if (!pts.length) return <div className="grid h-40 place-items-center text-sm text-muted">No data yet</div>;
  const x0 = Math.min(...pts.map((p) => p[0])), x1 = Math.max(...pts.map((p) => p[0]));
  const y0 = yDomain ? yDomain[0] : Math.min(...pts.map((p) => p[1]), ...hlines.map((h) => h.y));
  const y1 = yDomain ? yDomain[1] : Math.max(...pts.map((p) => p[1]), ...hlines.map((h) => h.y));
  const X = (x: number) => pad.l + ((x - x0) / (x1 - x0 || 1)) * (W - pad.l - pad.r);
  const Y = (y: number) => H - pad.b - ((y - y0) / (y1 - y0 || 1)) * (H - pad.t - pad.b);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => y0 + f * (y1 - y0));
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label={series.map((s) => s.name).join(", ")}>
      {ticks.map((t, i) => (
        <g key={i}>
          <line x1={pad.l} x2={W - pad.r} y1={Y(t)} y2={Y(t)} stroke="var(--line)" />
          <text x={pad.l - 6} y={Y(t) + 4} textAnchor="end" fontSize="11" fill="var(--muted)" className="num">{yFmt(t)}</text>
        </g>
      ))}
      {marker !== undefined && marker !== null && <line x1={X(marker)} x2={X(marker)} y1={pad.t} y2={H - pad.b} stroke="#EF4444" strokeDasharray="4 3" />}
      {hlines.map((h) => (
        <g key={h.label}>
          <line x1={pad.l} x2={W - pad.r} y1={Y(h.y)} y2={Y(h.y)} stroke={h.color} strokeDasharray="5 4" />
          <text x={W - pad.r - 2} y={Y(h.y) - 4} fontSize="10" textAnchor="end" fill={h.color}>{h.label}</text>
        </g>
      ))}
      {series.map((s) => {
        const ps = s.points.filter((p) => p[1] !== null) as [number, number][];
        const d = ps.map((p, i) => (i && step ? `H${X(p[0])}V${Y(p[1])}` : `${i ? "L" : "M"}${X(p[0])},${Y(p[1])}`)).join("");
        return <path key={s.name} d={d} fill="none" stroke={s.color} strokeWidth="2" />;
      })}
      <text x={pad.l} y={H - 8} fontSize="11" fill="var(--muted)">{xFmt(x0)}</text>
      <text x={W - pad.r} y={H - 8} fontSize="11" textAnchor="end" fill="var(--muted)">{xFmt(x1)}</text>
      {series.map((s, i) => (
        <g key={s.name} transform={`translate(${pad.l + 8 + i * 110}, ${pad.t + 4})`}>
          <rect width="10" height="10" rx="2" fill={s.color} /><text x="15" y="9" fontSize="11" fill="var(--text)">{s.name}</text>
        </g>
      ))}
    </svg>
  );
}

export function MiniBars({ bars, height = 200, xFmt = (x: number) => String(x), marker }:
  { bars: { x: number; y: number | null }[]; height?: number; xFmt?: (x: number) => string; marker?: number | null }) {
  const W = 640, H = height, pad = { l: 40, r: 8, t: 10, b: 26 };
  const vals = bars.map((b) => b.y ?? 0);
  const max = Math.max(1, ...vals.map((v) => Math.min(v, 5)));
  const bw = (W - pad.l - pad.r) / Math.max(1, bars.length);
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="PCR by strike">
      <line x1={pad.l} x2={W - pad.r} y1={H - pad.b - (1 / max) * (H - pad.t - pad.b)} y2={H - pad.b - (1 / max) * (H - pad.t - pad.b)} stroke="#F59E0B" strokeDasharray="4 3" />
      {bars.map((b, i) => {
        const v = Math.min(b.y ?? 0, 5);
        const h = (v / max) * (H - pad.t - pad.b);
        return <rect key={i} x={pad.l + i * bw + 1} y={H - pad.b - h} width={Math.max(1, bw - 2)} height={h}
          fill={(b.y ?? 0) >= 1 ? "var(--up)" : "var(--down)"} opacity={marker === b.x ? 1 : 0.75} />;
      })}
      <text x={pad.l - 6} y={pad.t + 10} fontSize="11" textAnchor="end" fill="var(--muted)">{max.toFixed(1)}</text>
      <text x={pad.l} y={H - 8} fontSize="11" fill="var(--muted)">{bars.length ? xFmt(bars[0].x) : ""}</text>
      <text x={W - pad.r} y={H - 8} fontSize="11" textAnchor="end" fill="var(--muted)">{bars.length ? xFmt(bars[bars.length - 1].x) : ""}</text>
    </svg>
  );
}
