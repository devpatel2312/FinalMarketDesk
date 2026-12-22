import { AlertTriangle, ChevronDown, Inbox, RefreshCw, X } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

export function Skeleton({ className = "", rows = 0 }: { className?: string; rows?: number }) {
  if (rows) return <div className="space-y-2">{Array.from({ length: rows }, (_, i) => <div key={i} className={`skeleton h-11 ${className}`} />)}</div>;
  return <div className={`skeleton ${className}`} />;
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const msg = error instanceof Error ? error.message : String(error);
  return (
    <div role="alert" className="panel flex flex-col items-center gap-3 p-8 text-center">
      <AlertTriangle className="h-8 w-8 text-down" aria-hidden />
      <div className="text-[15px] font-semibold">Could not load data</div>
      <div className="max-w-md text-sm text-muted">{msg}</div>
      {onRetry && <button className="btn" onClick={onRetry}><RefreshCw className="h-4 w-4" /> Retry</button>}
    </div>
  );
}

export function EmptyState({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="panel flex flex-col items-center gap-2 p-8 text-center">
      <Inbox className="h-8 w-8 text-muted" aria-hidden />
      <div className="text-[15px] font-semibold">{title}</div>
      {hint && <div className="max-w-md text-sm text-muted">{hint}</div>}
    </div>
  );
}

export function PageTitle({ children, right }: { children: ReactNode; right?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
      <h1 className="text-2xl font-semibold tracking-tight">{children}</h1>
      {right}
    </div>
  );
}

export function Segmented<T extends string>({ value, options, onChange, label }:
  { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="raised inline-flex p-0.5">
      {options.map((o) => (
        <button key={o.value} role="radio" aria-checked={value === o.value} onClick={() => onChange(o.value)}
          className={`rounded-[10px] px-3 py-1.5 text-[13px] font-semibold transition-colors ${value === o.value ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>
          {o.label}
        </button>
      ))}
    </div>
  );
}

/** A picklist from which several can be chosen. */
export function MultiSelect<T extends string>({ value, options, onChange, label, empty }:
  { value: T[]; options: readonly { id: T; name: string; hint?: string }[]; onChange: (v: T[]) => void; label: string; empty: string }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("pointerdown", away); document.addEventListener("focusin", away); document.addEventListener("keydown", key);
    return () => { document.removeEventListener("pointerdown", away); document.removeEventListener("focusin", away); document.removeEventListener("keydown", key); };
  }, [open]);
  const names = options.filter((o) => value.includes(o.id)).map((o) => o.name);
  return (
    <div ref={box} className="relative">
      <button type="button" aria-label={label} aria-expanded={open} onClick={() => setOpen(!open)} className="field flex w-full items-center gap-2 text-left font-semibold">
        <span className={`min-w-0 flex-1 ${names.length ? "" : "text-down"}`}>{names.join(", ") || empty}</span><ChevronDown className="h-4 w-4 shrink-0 text-muted" aria-hidden /></button>
      {open && <div role="group" aria-label={label} className="absolute inset-x-0 top-full z-20 mt-1 rounded-xl border border-line bg-surface p-1.5 shadow-2xl">{options.map((o) => (
        <label key={o.id} className="flex cursor-pointer items-start gap-2.5 rounded-lg px-2.5 py-2 text-[13.5px] hover:bg-raised">
          <input type="checkbox" className="mt-1" checked={value.includes(o.id)} onChange={(e) => onChange(options.filter((x) => (x.id === o.id ? e.target.checked : value.includes(x.id))).map((x) => x.id))} />
          <span className="font-semibold">{o.name}{o.hint && <span className="block text-[12px] font-normal text-muted">{o.hint}</span>}</span></label>))}</div>}
    </div>
  );
}

export function Select({ value, onChange, options, label, className = "" }:
  { value: string; onChange: (v: string) => void; options: { value: string; label: string }[]; label: string; className?: string }) {
  return (
    <label className={`raised inline-flex items-center gap-2 px-3 py-1.5 ${className}`}>
      <span className="sr-only">{label}</span>
      <select aria-label={label} value={value} onChange={(e) => onChange(e.target.value)}
        className="bg-transparent text-[14px] font-semibold outline-none [&>option]:bg-surface">
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </label>
  );
}

/** Side panel on desktop, bottom sheet on mobile. */
export function Sheet({ open, onClose, title, children, side = "right", wide = false }:
  { open: boolean; onClose: () => void; title: string; children: ReactNode; side?: "right" | "bottom"; wide?: boolean }) {
  // Escape closes. The listener is registered once per opening and calls the latest onClose through
  // a ref: re-registering it on every render could drop the very Escape press that triggered a
  // synchronous re-render elsewhere (a listener removed mid-dispatch never fires).
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (!open) return;
    const k = (e: KeyboardEvent) => { if (e.key === "Escape") closeRef.current(); };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [open]);
  if (!open) return null;
  const pos = side === "bottom"
    ? "inset-x-0 bottom-0 max-h-[85vh] rounded-t-[18px]"
    : `inset-x-0 bottom-0 max-h-[88vh] rounded-t-[18px] md:inset-y-0 md:right-0 md:left-auto md:max-h-none md:rounded-none md:rounded-l-[18px] ${wide ? "md:w-[720px]" : "md:w-[440px]"}`;
  // Portalled to <body>: the page wrapper (<main class="page-in">) keeps a transform animation filled,
  // which makes it the containing block for position:fixed - the sheet would be placed relative to the
  // whole (tall, scrolled) page instead of the viewport and end up off-screen.
  return createPortal(
    <div className="fixed inset-0 z-50" role="dialog" aria-modal="true" aria-label={title}>
      <div className="absolute inset-0 bg-black/50" onClick={onClose} />
      <div className={`page-in absolute flex flex-col overflow-hidden border border-line bg-surface shadow-2xl ${pos}`}>
        <div className="flex items-center justify-between border-b border-line px-5 py-3">
          <h2 className="text-[16px] font-semibold">{title}</h2>
          <button className="icon-btn" onClick={onClose} aria-label="Close"><X className="h-5 w-5" /></button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto p-5">{children}</div>
      </div>
    </div>,
    document.body,
  );
}

export function Sparkline({ values, up, width = 120, height = 36 }: { values: number[]; up?: boolean; width?: number; height?: number }) {
  if (values.length < 2) return <div style={{ width, height }} className="skeleton" />;
  const lo = Math.min(...values), hi = Math.max(...values);
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * width},${height - 2 - ((v - lo) / (hi - lo || 1)) * (height - 4)}`);
  const color = up === undefined ? "var(--muted)" : up ? "var(--up)" : "var(--down)";
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden>
      <polyline points={pts.join(" ")} fill="none" stroke={color} strokeWidth="1.6" strokeLinejoin="round" />
    </svg>
  );
}

export function Stat({ label, value, sub, tone }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "up" | "down" }) {
  return (
    <div className="raised px-4 py-3">
      <div className="text-[12px] font-semibold uppercase tracking-wide text-muted">{label}</div>
      <div className={`num mt-1 text-[18px] font-semibold ${tone === "up" ? "text-up" : tone === "down" ? "text-down" : ""}`}>{value}</div>
      {sub && <div className="mt-0.5 text-[12px] text-muted">{sub}</div>}
    </div>
  );
}

export function Dot({ ok }: { ok: boolean | null }) {
  return <span aria-hidden className={`inline-block h-2.5 w-2.5 rounded-full ${ok === null ? "bg-muted" : ok ? "bg-up" : "bg-down"}`} />;
}
