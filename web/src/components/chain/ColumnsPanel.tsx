/** Columns panel (TASK 5): every field from Nubra and Binance (lib/fields.json + fields discovered in the
 *  live data), grouped, searchable, with group select / deselect all, drag to reorder, "Select all
 *  fields", "Reset to default" and named presets (save, rename, delete). One selection for calls and
 *  puts (puts mirror the order). Stored in localStorage with the other preferences. */
import { ArrowDown, ArrowUp, Check, GripVertical, Pencil, RotateCcw, Search, Trash2, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { type ColumnPreset, DEFAULT_CALL_COLUMNS, usePrefs } from "../../lib/store";
import type { Row } from "../../lib/types";
import { Sheet } from "../ui";
import { allColumns, BUILTIN_PRESETS, type ColDef, colDef, GROUPS } from "./columns";

const same = (a: string[], b: string[]) => a.length === b.length && a.every((x, i) => x === b[i]);

export function ColumnsPanel({ open, onClose, rows = [] }: { open: boolean; onClose: () => void; rows?: Row[] }) {
  const { columns, columnPresets, set } = usePrefs();
  const [q, setQ] = useState("");
  const all = useMemo(() => allColumns(rows), [rows]);
  const setCols = (c: string[]) => set({ columns: [...new Set(c)] });
  const on = new Set(columns);
  const term = q.trim().toLowerCase();
  const match = (c: ColDef) => !term || c.label.toLowerCase().includes(term) || c.id.includes(term) || c.group.toLowerCase().includes(term);
  const groups = GROUPS.map((g) => ({ g, cols: all.filter((c) => c.group === g) })).filter((x) => x.cols.length);

  const toggle = (id: string) => setCols(on.has(id) ? columns.filter((c) => c !== id) : [...columns, id]);
  const setGroup = (cols: ColDef[], value: boolean) => {
    const ids = cols.map((c) => c.id);
    setCols(value ? [...columns, ...ids.filter((id) => !on.has(id))] : columns.filter((c) => !ids.includes(c)));
  };

  return (
    <Sheet open={open} onClose={onClose} title="Columns" wide>
      <div data-testid="columns-panel" className="space-y-5">
        {/* toolbar */}
        <div className="flex flex-wrap items-center gap-2">
          <label className="raised flex min-w-[220px] flex-1 items-center gap-2 px-3 py-2">
            <Search className="h-4 w-4 text-muted" aria-hidden />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Search ${all.length} fields…`}
              aria-label="Search fields" data-testid="columns-search" className="w-full bg-transparent text-[14px] outline-none" />
            {q && <button className="text-muted" aria-label="Clear search" onClick={() => setQ("")}><X className="h-4 w-4" /></button>}
          </label>
          <button className="btn" data-testid="columns-select-all" onClick={() => setCols([...columns, ...all.map((c) => c.id)])}>
            Select all fields
          </button>
          <button className="btn-ghost" data-testid="columns-reset" onClick={() => setCols(DEFAULT_CALL_COLUMNS)}>
            <RotateCcw className="h-4 w-4" /> Reset to default
          </button>
        </div>
        <p className="text-[12.5px] text-muted">
          {columns.length} of {all.length} fields shown on each side. The order is the call side, outermost first, ending
          at the strike; puts mirror it. Highlights (highest = blue, ≥ threshold % = yellow) and footer totals apply to
          every numeric column.
        </p>

        <Presets columns={columns} presets={columnPresets} onApply={setCols} onChange={(p) => set({ columnPresets: p })} />

        <Shown columns={columns} onChange={setCols} />

        {/* all fields by group */}
        <section aria-label="All fields" className="space-y-4">
          {groups.map(({ g, cols }) => {
            const visible = cols.filter(match);
            if (!visible.length) return null;
            const nOn = cols.filter((c) => on.has(c.id)).length;
            return (
              <div key={g} data-testid="columns-group" data-group={g}>
                <div className="mb-2 flex items-center justify-between gap-2 border-b border-line pb-1.5">
                  <GroupCheck label={`${g} (${nOn}/${cols.length})`} state={nOn === 0 ? "none" : nOn === cols.length ? "all" : "some"}
                    onChange={(v) => setGroup(cols, v)} group={g} />
                  <span className="flex gap-1 text-[12px]">
                    <button className="btn-ghost px-2 py-0.5" onClick={() => setGroup(cols, true)} aria-label={`Select all ${g}`}>All</button>
                    <button className="btn-ghost px-2 py-0.5" onClick={() => setGroup(cols, false)} aria-label={`Deselect all ${g}`}>None</button>
                  </span>
                </div>
                <div className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
                  {visible.map((c) => (
                    <label key={c.id} className="flex cursor-pointer items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-raised" title={c.hint}>
                      <input type="checkbox" checked={on.has(c.id)} onChange={() => toggle(c.id)} data-testid="columns-field" data-key={c.id}
                        className="h-4 w-4 accent-[var(--accent)]" />
                      <span className="flex-1 text-[13.5px]">{c.label}{c.dynamic && <span className="ml-1 rounded bg-raised px-1 text-[10.5px] text-muted">new</span>}</span>
                      <span className="text-[11px] text-muted">{c.kind}</span>
                    </label>
                  ))}
                </div>
              </div>
            );
          })}
          {term && !groups.some(({ cols }) => cols.some(match)) && <p className="text-[13px] text-muted">No field matches “{q}”.</p>}
        </section>
      </div>
    </Sheet>
  );
}

function GroupCheck({ label, state, onChange, group }: { label: string; state: "all" | "some" | "none"; onChange: (v: boolean) => void; group: string }) {
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { if (ref.current) ref.current.indeterminate = state === "some"; }, [state]);
  return (
    <label className="flex cursor-pointer items-center gap-2 text-[13px] font-semibold uppercase tracking-wide text-muted">
      <input ref={ref} type="checkbox" checked={state === "all"} onChange={() => onChange(state !== "all")}
        data-testid="columns-group-toggle" data-group={group} className="h-4 w-4 accent-[var(--accent)]" />
      {label}
    </label>
  );
}

/** The chosen columns in order: drag to reorder (mouse), arrows / Alt+Up/Down (touch, keyboard). */
function Shown({ columns, onChange }: { columns: string[]; onChange: (c: string[]) => void }) {
  const [drag, setDrag] = useState<number | null>(null);
  const [over, setOver] = useState<number | null>(null);
  const move = (from: number, to: number) => {
    if (to < 0 || to >= columns.length || from === to) return;
    const c = [...columns];
    const [x] = c.splice(from, 1);
    c.splice(to, 0, x);
    onChange(c);
  };
  return (
    <section aria-label="Shown columns">
      <h3 className="mb-2 text-[13px] font-semibold uppercase tracking-wide text-muted">Shown ({columns.length}) · drag to reorder</h3>
      {!columns.length && <p className="text-[13px] text-muted">No columns selected: only the strike is shown.</p>}
      <ol className="max-h-[260px] space-y-1 overflow-y-auto pr-1" data-testid="columns-shown">
        {columns.map((id, i) => {
          const d = colDef(id);
          return (
            <li key={id} draggable data-testid="columns-shown-item" data-key={id}
              onDragStart={(e) => { setDrag(i); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", id); }}
              onDragOver={(e) => { e.preventDefault(); setOver(i); }}
              onDragLeave={() => setOver((o) => (o === i ? null : o))}
              onDrop={(e) => { e.preventDefault(); if (drag !== null) move(drag, i); setDrag(null); setOver(null); }}
              onDragEnd={() => { setDrag(null); setOver(null); }}
              tabIndex={0}
              onKeyDown={(e) => { if (e.altKey && e.key === "ArrowUp") { e.preventDefault(); move(i, i - 1); } if (e.altKey && e.key === "ArrowDown") { e.preventDefault(); move(i, i + 1); } }}
              aria-label={`${d?.label ?? id}, position ${i + 1}. Alt+Up / Alt+Down to move`}
              className={`raised flex items-center gap-2 px-2 py-1.5 ${drag === i ? "opacity-50" : ""} ${over === i && drag !== i ? "ring-2 ring-accent" : ""}`}>
              <GripVertical className="h-4 w-4 shrink-0 cursor-grab text-muted" aria-hidden />
              <span className="num w-6 text-right text-[11px] text-muted">{i + 1}</span>
              <span className="flex-1 truncate text-[13.5px] font-medium">{d?.label ?? id}</span>
              <span className="hidden text-[11px] text-muted sm:inline">{d?.group}</span>
              <button className="icon-btn h-7 w-7" aria-label={`Move ${d?.label ?? id} up`} onClick={() => move(i, i - 1)}><ArrowUp className="h-3.5 w-3.5" /></button>
              <button className="icon-btn h-7 w-7" aria-label={`Move ${d?.label ?? id} down`} onClick={() => move(i, i + 1)}><ArrowDown className="h-3.5 w-3.5" /></button>
              <button className="icon-btn h-7 w-7" aria-label={`Remove ${d?.label ?? id}`} onClick={() => onChange(columns.filter((c) => c !== id))}><X className="h-3.5 w-3.5" /></button>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function Presets({ columns, presets, onApply, onChange }:
  { columns: string[]; presets: ColumnPreset[]; onApply: (c: string[]) => void; onChange: (p: ColumnPreset[]) => void }) {
  const [name, setName] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const taken = (n: string, except?: string) => [...BUILTIN_PRESETS, ...presets].some((p) => p.id !== except && p.name.toLowerCase() === n.trim().toLowerCase());
  const save = () => {
    const n = name.trim();
    if (!n || taken(n)) return;
    onChange([...presets, { id: `user:${Date.now().toString(36)}`, name: n, columns: [...columns] }]);
    setName("");
  };
  const rename = (id: string) => {
    const n = draft.trim();
    if (n && !taken(n, id)) onChange(presets.map((p) => (p.id === id ? { ...p, name: n } : p)));
    setEditing(null);
  };
  const row = (p: ColumnPreset, builtin: boolean) => {
    const active = same(p.columns, columns);
    return (
      <li key={p.id} data-testid="columns-preset" data-name={p.name} data-active={active ? "1" : ""}
        className={`raised flex items-center gap-2 px-3 py-1.5 ${active ? "ring-2 ring-accent" : ""}`}>
        {editing === p.id ? (
          <>
            <input autoFocus value={draft} onChange={(e) => setDraft(e.target.value)} aria-label="Preset name" data-testid="columns-preset-rename-input"
              onKeyDown={(e) => { if (e.key === "Enter") rename(p.id); if (e.key === "Escape") { e.stopPropagation(); setEditing(null); } }}
              className="field flex-1 py-1 text-[13.5px]" />
            <button className="icon-btn h-7 w-7" aria-label="Save name" data-testid="columns-preset-rename-save" onClick={() => rename(p.id)}><Check className="h-3.5 w-3.5" /></button>
          </>
        ) : (
          <>
            <button className="flex-1 text-left text-[13.5px] font-medium" onClick={() => onApply(p.columns)} data-testid="columns-preset-apply"
              aria-label={`Apply preset ${p.name}`}>
              {p.name} <span className="text-[11.5px] text-muted">· {p.columns.length} columns{builtin ? " · built-in" : ""}</span>
            </button>
            {!builtin && <>
              <button className="icon-btn h-7 w-7" aria-label={`Rename ${p.name}`} data-testid="columns-preset-rename"
                onClick={() => { setEditing(p.id); setDraft(p.name); }}><Pencil className="h-3.5 w-3.5" /></button>
              <button className="icon-btn h-7 w-7" aria-label={`Delete ${p.name}`} data-testid="columns-preset-delete"
                onClick={() => onChange(presets.filter((x) => x.id !== p.id))}><Trash2 className="h-3.5 w-3.5" /></button>
            </>}
          </>
        )}
      </li>
    );
  };
  return (
    <section aria-label="Presets">
      <h3 className="mb-2 text-[13px] font-semibold uppercase tracking-wide text-muted">Presets</h3>
      <ul className="mb-2 grid gap-1.5 sm:grid-cols-2">
        {BUILTIN_PRESETS.map((p) => row(p, true))}
        {presets.map((p) => row(p, false))}
      </ul>
      <div className="flex gap-2">
        <input value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => e.key === "Enter" && save()}
          placeholder="Name for the current columns" aria-label="New preset name" data-testid="columns-preset-name" className="field flex-1" />
        <button className="btn" onClick={save} disabled={!name.trim() || taken(name)} data-testid="columns-preset-save">Save preset</button>
      </div>
      {name.trim() && taken(name) && <p className="mt-1 text-[12px] text-down">A preset with this name already exists.</p>}
    </section>
  );
}
