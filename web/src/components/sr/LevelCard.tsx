/** Summary-strip card for one support / resistance level (docs/SR_SPEC.md sections 1-2):
 *  strike + ONE metric label + ONE value (other metric only in the hover tooltip), and the state chip
 *  (colour + label + arrow + x2/x3 badge - colour is never the only signal). */
import { ArrowDown, ArrowUp } from "lucide-react";
import type { SREvent, SRSide } from "../../lib/sr";
import { describe } from "../../lib/srEvents";
import { levelView, withEvent } from "../../lib/srLevel";
import { isDark } from "../../lib/srTokens";
import { COLOURS, lighten, STATES, stateStyle, stateTitle } from "../../lib/states";
import { usePrefs } from "../../lib/store";

export function StateChip({ code }: { code: string }) {
  const d = STATES[code];
  if (!d) return null;
  const Arrow = d.arrow === "up" ? ArrowUp : d.arrow === "down" ? ArrowDown : null;
  return (
    <span className="inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 text-[12px] font-bold"
      style={stateStyle(code, isDark())} title={stateTitle(code)} data-testid="sr-state" data-state={code}>
      {Arrow && <Arrow className="h-3.5 w-3.5" aria-hidden />}
      {d.label}
      {d.badge && <span className="rounded bg-black/20 px-1 text-[10.5px] leading-4" aria-label={`intensity ${d.badge}`}>{d.badge}</span>}
    </span>
  );
}

/** An event by name: "Sup (WTT) Shifted from Bottom". */
export function EventChip({ e }: { e: Pick<SREvent, "side" | "state" | "origin"> }) {
  const d = describe(e), c = COLOURS[d.colour], Arrow = d.up ? ArrowUp : ArrowDown;
  return (
    <span className="inline-flex min-w-[9.5rem] items-center gap-1 rounded-lg px-2 py-0.5 text-[11.5px] font-bold md:min-w-0 md:whitespace-nowrap" data-testid="sr-event-name"
      style={{ background: c.fill, color: c.text, border: `1px solid ${isDark() ? lighten(c.fill, 0.45) : c.text}` }}>
      <Arrow className="h-3.5 w-3.5 shrink-0" aria-hidden />{d.name}
    </span>
  );
}

export function LevelCard({ title, side, fmt, align = "start", status, onOpen }:
  { title: "Resistance" | "Support"; side: SRSide | null | undefined; fmt: (n: number) => string;
    tone?: "up" | "down"; align?: "start" | "end"; status?: string; onOpen?: () => void }) {
  const rise = usePrefs((p) => p.srRise);
  const { level, now } = side ? withEvent(side, rise) : { level: null, now: null };
  const v = levelView(level, fmt);
  const ev = now && side ? { ...now, side: side.side } : null, d = ev && describe(ev);
  const code = ev ? undefined : side?.state?.code;               // a server without `events`: its own state
  const text = d ? `${d.name}: ${d.signal}` : code ? stateTitle(code) : "";
  const edge = d ? COLOURS[d.colour].fill : code && STATES[code] ? stateStyle(code, isDark()).background : "var(--line)";
  return (
    <div className={`panel flex flex-col justify-center gap-1.5 px-4 py-3 ${align === "end" ? "md:items-end" : ""} ${onOpen ? "cursor-pointer transition-colors hover:border-accent focus-visible:border-accent" : ""}`}
      style={{ borderLeft: `5px solid ${edge}` }}
      role={onOpen ? "button" : undefined} tabIndex={onOpen ? 0 : undefined} data-testid={`sr-card-${title.toLowerCase()}`}
      onClick={onOpen}
      onKeyDown={onOpen ? (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpen(); } } : undefined}
      title={v ? `${v.tooltip}${text ? `\n${text}` : ""}` : undefined}
      aria-label={v ? `${onOpen ? "Open history: " : ""}${title} ${v.strike}, ${v.label}, ${v.pctKind ?? ""} ${v.pct}${v.pctStrike ? ` at ${v.pctStrike}` : ""}${text ? `, ${text}` : ""}` : `${title}: ${status ?? "waiting for data"}`}>
      <span className="text-[13px] font-semibold text-muted">{title}</span>
      {v ? (
        <>
          <span className="flex flex-wrap items-baseline gap-2" data-testid={`sr-${title.toLowerCase()}`}>
            <b className="num text-[20px]">{v.strike}</b>
            <span className="rounded-full border border-line px-2 py-0.5 text-[11.5px] font-bold" data-testid="sr-label">{v.label}</span>
            <span className="num text-[16px] font-bold" data-testid="sr-pct">{v.pct}</span>
            {v.pctStrike && <span className="num text-[12.5px] text-muted" title={`${v.pctKind} strike`}>@ {v.pctStrike}</span>}
          </span>
          {ev && d && <span className="flex flex-wrap items-center gap-2"><EventChip e={ev} />
            <span className={`text-[12.5px] font-semibold ${d.up ? "text-up" : "text-down"}`}>{d.signal}</span>
            {ev.moving && <span className="text-[11.5px] text-muted">settling…</span>}</span>}
          {code && <span className="flex items-center gap-2"><StateChip code={code} />
            {side?.settling && <span className="text-[11.5px] text-muted">settling…</span>}</span>}
        </>
      ) : (
        <span className="text-[14px] text-muted">{status ?? "waiting for data"}</span>
      )}
      {v?.pending && <span className="text-[11.5px] text-muted">{v.pending} challenging (noise guard)</span>}
    </div>
  );
}
