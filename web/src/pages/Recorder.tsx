import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ColumnDef, flexRender, getCoreRowModel, useReactTable } from "@tanstack/react-table";
import { AlertTriangle, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Dot, ErrorState, PageTitle, Sheet, Skeleton, Stat } from "../components/ui";
import { api, useStatus } from "../lib/api";
import { bytes, indian, timeIST } from "../lib/format";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function Table<T>({ data, columns, empty }: { data: T[]; columns: ColumnDef<T, any>[]; empty: string }) {
  const t = useReactTable({ data, columns, getCoreRowModel: getCoreRowModel() });
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-[14px]">
        <thead className="bg-raised text-[13px] text-muted">
          {t.getHeaderGroups().map((g) => (
            <tr key={g.id}>{g.headers.map((h) => <th key={h.id} className="px-3 py-2 text-left font-semibold">{flexRender(h.column.columnDef.header, h.getContext())}</th>)}</tr>
          ))}
        </thead>
        <tbody>
          {t.getRowModel().rows.map((r) => (
            <tr key={r.id} className="border-t border-line">{r.getVisibleCells().map((c) => <td key={c.id} className="px-3 py-2.5">{flexRender(c.column.columnDef.cell, c.getContext())}</td>)}</tr>
          ))}
          {!data.length && <tr><td colSpan={columns.length} className="px-3 py-6 text-center text-muted">{empty}</td></tr>}
        </tbody>
      </table>
    </div>
  );
}

function ScheduleForm({ initial, onClose }: { initial: any | null; onClose: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState(initial ?? { group: "nubra_india", name: "", start_time: "09:15", end_time: "15:30", days: [0, 1, 2, 3, 4], enabled: true, instruments: [] });
  const [err, setErr] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => api(initial?.id ? `/api/schedules/${initial.id}` : "/api/schedules", { method: initial?.id ? "PUT" : "POST", body: JSON.stringify(f) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["status"] }); onClose(); },
    onError: (e: any) => setErr(e.message),
  });
  return (
    <Sheet open onClose={onClose} title={initial?.id ? "Edit schedule" : "New schedule"}>
      <div className="space-y-4">
        <label className="block"><span className="mb-1 block text-[13px] font-semibold text-muted">Name</span>
          <input className="field w-full" value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></label>
        <label className="block"><span className="mb-1 block text-[13px] font-semibold text-muted">Group</span>
          <select className="field w-full" value={f.group} onChange={(e) => setF({ ...f, group: e.target.value })}>
            <option value="nubra_india">nubra_india (indices, stocks, F&O)</option>
            <option value="binance_crypto">binance_crypto (24/7)</option>
            <option value="custom">custom list</option>
          </select></label>
        {f.group === "custom" && (
          <label className="block"><span className="mb-1 block text-[13px] font-semibold text-muted">Instrument ids (one per line)</span>
            <textarea className="field num h-28 w-full" value={f.instruments.join("\n")} onChange={(e) => setF({ ...f, instruments: e.target.value.split(/\s+/).filter(Boolean) })} /></label>
        )}
        <div className="grid grid-cols-2 gap-3">
          <label><span className="mb-1 block text-[13px] font-semibold text-muted">Start (IST)</span>
            <input type="time" step={1} className="field w-full" value={f.start_time} onChange={(e) => setF({ ...f, start_time: e.target.value })} /></label>
          <label><span className="mb-1 block text-[13px] font-semibold text-muted">End (IST)</span>
            <input type="time" step={1} className="field w-full" value={f.end_time} onChange={(e) => setF({ ...f, end_time: e.target.value })} /></label>
        </div>
        <fieldset><legend className="mb-1 text-[13px] font-semibold text-muted">Days</legend>
          <div className="flex flex-wrap gap-1.5">{DAYS.map((d, i) => (
            <button key={d} type="button" className="chip" aria-pressed={f.days.includes(i)}
              onClick={() => setF({ ...f, days: f.days.includes(i) ? f.days.filter((x: number) => x !== i) : [...f.days, i].sort() })}>{d}</button>
          ))}</div></fieldset>
        <label className="flex items-center gap-2"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /> Enabled</label>
        <p className="text-[12.5px] text-muted">Saving inside the window starts recording immediately. nubra_india skips NSE/BSE holidays.</p>
        {err && <div role="alert" className="text-[13px] text-down">{err}</div>}
        <button className="btn" onClick={() => save.mutate()} disabled={save.isPending}>{save.isPending ? "Saving…" : "Save"}</button>
      </div>
    </Sheet>
  );
}

export default function RecorderPage() {
  const status = useStatus(3_000);
  const stats = useQuery({ queryKey: ["stats"], queryFn: () => api("/api/stats"), refetchInterval: 15_000 });
  const gaps = useQuery({ queryKey: ["gaps"], queryFn: () => api<any[]>("/api/gaps?limit=50"), refetchInterval: 30_000 });
  const days = useQuery({ queryKey: ["days"], queryFn: () => api<any[]>("/api/recording-days"), refetchInterval: 60_000 });
  const qc = useQueryClient();
  const del = useMutation({ mutationFn: (id: number) => api(`/api/schedules/${id}`, { method: "DELETE" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["status"] }) });
  const [edit, setEdit] = useState<any | null | undefined>(undefined);
  if (status.isLoading) return <Skeleton rows={8} />;
  if (status.error) return <ErrorState error={status.error} onRetry={() => status.refetch()} />;
  const st = status.data;
  const u = st.universe;
  const p = st.pipeline;
  const used = u.depth_subscriptions / (u.depth_limit || 10000);

  const schedCols: ColumnDef<any, any>[] = [
    { header: "", id: "dot", cell: ({ row }) => <Dot ok={row.original.running} /> },
    { header: "Name", accessorKey: "name", cell: ({ row }) => <span className="font-medium">{row.original.name || row.original.group}</span> },
    { header: "Group", accessorKey: "group" },
    { header: "Window (IST)", id: "w", cell: ({ row }) => <span className="num">{row.original.start_time}–{row.original.end_time}</span> },
    { header: "Days", id: "d", cell: ({ row }) => row.original.days.map((d: number) => DAYS[d]).join(" ") },
    { header: "State", id: "s", cell: ({ row }) => row.original.running ? <span className="font-semibold text-up">Recording</span> : row.original.enabled ? "Waiting" : <span className="text-muted">Disabled</span> },
    { header: "", id: "a", cell: ({ row }) => (
      <div className="flex justify-end gap-1">
        <button className="btn-ghost" onClick={() => setEdit(row.original)}>Edit</button>
        <button className="icon-btn" aria-label="Delete schedule" onClick={() => confirm("Delete this schedule?") && del.mutate(row.original.id)}><Trash2 className="h-4 w-4" /></button>
      </div>) },
  ];
  const gapCols: ColumnDef<any, any>[] = [
    { header: "Source", accessorKey: "source" }, { header: "Shard", accessorKey: "shard" },
    { header: "Start", id: "s", cell: ({ row }) => <span className="num">{timeIST(row.original.start)}</span> },
    { header: "Duration", id: "d", cell: ({ row }) => <span className="num">{row.original.end ? `${((row.original.end - row.original.start) / 1000).toFixed(1)} s` : "open"}</span> },
    { header: "Reason", accessorKey: "reason" }, { header: "Backfilled", id: "b", cell: ({ row }) => (row.original.backfilled ? "yes" : "no") },
  ];
  const tables = Object.entries(stats.data?.tables ?? {}) as [string, any[]][];
  return (
    <div>
      <PageTitle right={<button className="btn" onClick={() => setEdit(null)}><Plus className="h-4 w-4" /> New schedule</button>}>Recorder</PageTitle>
      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4 xl:grid-cols-6">
        <Stat label="Login" value={st.mock ? "mock" : st.login.logged_in ? "logged in" : "logged out"} tone={st.mock || st.login.logged_in ? "up" : "down"}
          sub={st.next_login ? `next auto-login ${new Date(st.next_login).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" })}` : st.login.totp_auto === false ? "TOTP: interactive" : undefined} />
        <Stat label="Depth subscriptions" value={`${indian(u.depth_subscriptions)} / ${indian(u.depth_limit)}`} tone={used > 0.9 ? "down" : undefined} sub={`${(used * 100).toFixed(1)}% of Nubra limit${u.trimmed ? ` · ${u.trimmed} trimmed` : ""}`} />
        <Stat label="Rows inserted" value={indian(p.inserted)} sub={`${indian(p.received)} received`} />
        <Stat label="Buffer" value={bytes(p.buffer_bytes)} sub={`cap ${bytes(p.cap_bytes)} · ${indian(p.buffer_rows)} rows`} />
        <Stat label="WAL" value={bytes(p.wal_bytes)} sub={`${p.wal_segments} segment(s) pending`} tone={p.wal_segments > 5 ? "down" : undefined} />
        <Stat label="Anchor coverage" value={`${st.anchors.prev_close_pct}% / ${st.anchors.day_open_pct}%`} sub="prev close / day open (options)" />
      </div>
      {u.warnings?.length > 0 && <div className="panel mb-4 border-strike/50 p-3 text-[13px]">{u.warnings.map((w: string, i: number) => <div key={i} className="flex items-start gap-2"><AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-strike" aria-hidden />{w}</div>)}</div>}
      {p.last_error && <div role="alert" className="panel mb-4 border-down/50 p-3 text-[13px] text-down">Storage: {p.last_error} (data is safe in the WAL and will be retried)</div>}

      <section className="panel mb-4 overflow-hidden"><h2 className="px-4 pt-3 text-[15px] font-semibold">Schedules</h2>
        <Table data={st.schedules} columns={schedCols} empty="No schedules" /></section>

      <section className="mb-4 grid gap-4 xl:grid-cols-2">
        <div className="panel overflow-hidden"><h2 className="px-4 pt-3 text-[15px] font-semibold">Feeds</h2>
          <div className="space-y-2 p-4">
            {Object.entries(st.feeds).map(([k, f]: any) => (
              <div key={k} className="raised p-3">
                <div className="flex items-center gap-2"><Dot ok={f.state === "streaming" || String(f.state).startsWith("idle")} /><b>{k}</b><span className="text-muted">{f.state}</span></div>
                {f.error && <div className="mt-1 text-[13px] text-down">{f.error}</div>}
                {(f.shards ?? f.streams ?? []).map((s: any) => (
                  <div key={s.name} className="num mt-1 flex gap-3 text-[12.5px] text-muted"><span>{s.name}</span><span>{s.connected ? "connected" : "down"}</span>
                    {s.silent_s !== null && s.silent_s !== undefined && <span>silent {s.silent_s}s</span>}{s.depth_levels ? <span>{s.depth_levels} levels</span> : null}</div>
                ))}
              </div>
            ))}
          </div>
        </div>
        <div className="panel overflow-hidden"><h2 className="px-4 pt-3 text-[15px] font-semibold">Storage ({stats.data?.engine ?? "…"})</h2>
          <div className="p-4">
            {tables.map(([t, rows]) => {
              const last = rows[rows.length - 1];
              return (
                <div key={t} className="num flex justify-between border-b border-line py-1.5 text-[13.5px]">
                  <span className="font-sans font-medium">{t}</span>
                  <span className="text-muted">{last ? `${last.day}: ${indian(last.rows)} rows · ${bytes(last.bytes)}/day` : "—"}</span>
                </div>
              );
            })}
            {stats.data?.active_instruments && <div className="mt-3 text-[13px] text-muted">Active instruments (last 60 s): {Object.entries(stats.data.active_instruments).map(([k, v]) => `${k} ${indian(v as number)}`).join(" · ")}</div>}
          </div>
        </div>
      </section>

      <section className="mb-4 grid gap-4 xl:grid-cols-2">
        <div className="panel overflow-hidden"><h2 className="px-4 pt-3 text-[15px] font-semibold">Gaps</h2><Table data={gaps.data ?? []} columns={gapCols} empty="No gaps recorded" /></div>
        <div className="panel overflow-hidden"><h2 className="px-4 pt-3 text-[15px] font-semibold">Recording days</h2>
          <Table data={days.data ?? []} empty="No completed days yet" columns={[
            { header: "Day", accessorKey: "day" }, { header: "Group", accessorKey: "group" },
            { header: "Rows", id: "r", cell: ({ row }: any) => <span className="num">{indian(row.original.rows)}</span> },
            { header: "Complete", id: "c", cell: ({ row }: any) => (row.original.complete ? <span className="text-up">verified</span> : <span className="text-down">check</span>) },
          ]} /></div>
      </section>
      {edit !== undefined && <ScheduleForm initial={edit} onClose={() => setEdit(undefined)} />}
    </div>
  );
}
