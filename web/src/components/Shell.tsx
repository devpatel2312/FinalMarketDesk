import { useQueryClient } from "@tanstack/react-query";
import {
  Activity, Bitcoin, CandlestickChart, ChevronsLeft, ChevronsRight, GitCompare, History, House, Layers, LayoutGrid, RadioTower,
  Search, Settings, WifiOff,
} from "lucide-react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { useConn, usePrefs, useView } from "../lib/store";
import type { Instrument } from "../lib/types";

export const APPS = [
  { to: "/chain", name: "Option Chain", icon: LayoutGrid },
  { to: "/crypto/chain", name: "Crypto Option Chain", icon: Bitcoin },
  { to: "/charts", name: "Charts", icon: CandlestickChart },
  { to: "/crypto/charts", name: "Crypto Charts", icon: CandlestickChart },
  { to: "/compare", name: "Compare", icon: GitCompare },
  { to: "/depth", name: "Market Depth", icon: Layers },
  { to: "/crypto/depth", name: "Crypto Market Depth", icon: Layers },
  { to: "/orderflow", name: "Order Flow", icon: Activity },
  { to: "/crypto/orderflow", name: "Crypto Order Flow", icon: Activity },
  { to: "/history", name: "History", icon: History },
  { to: "/recorder", name: "Recorder", icon: RadioTower },
  { to: "/settings", name: "Settings", icon: Settings },
] as const;

const TABS = [
  { to: "/", name: "Home", icon: House },
  { to: "/chain", name: "Chain", icon: LayoutGrid },
  { to: "/charts", name: "Charts", icon: CandlestickChart },
  { to: "/depth", name: "Depth", icon: Layers },
  { to: "/recorder", name: "Recorder", icon: RadioTower },
];

function ConnBanner() {
  const { state, polling } = useConn();
  const qc = useQueryClient();
  if (state === "open") return null;
  return (
    <div role="status" className="sticky top-0 z-40 flex items-center justify-center gap-2 bg-down/90 px-3 py-1.5 text-[13px] font-semibold text-white">
      <WifiOff className="h-4 w-4" aria-hidden />
      {state === "connecting" ? "Connecting…" : "Disconnected - reconnecting"}
      {polling && <span className="font-normal opacity-90">· refreshing every 30 s</span>}
      <button className="ml-2 rounded-md bg-white/20 px-2 py-0.5" onClick={() => qc.invalidateQueries()}>Refresh now</button>
    </div>
  );
}

function Dock() {
  const { dockCollapsed, set } = usePrefs();
  return (
    <nav aria-label="Apps" className={`frost sticky top-0 hidden h-screen shrink-0 flex-col border-r border-line md:flex ${dockCollapsed ? "w-[68px]" : "w-[232px]"}`}>
      <NavLink to="/" className="flex items-center gap-3 px-4 py-4" aria-label="Home">
        <img src="/icon.svg" alt="" className="h-8 w-8" />
        {!dockCollapsed && <span className="text-[15px] font-semibold">Market Terminal</span>}
      </NavLink>
      <div className="flex-1 space-y-0.5 overflow-y-auto px-2">
        <DockItem to="/" name="Home" icon={House} collapsed={dockCollapsed} end />
        {APPS.map((a) => <DockItem key={a.to} {...a} collapsed={dockCollapsed} />)}
      </div>
      <button className="m-2 flex items-center gap-2 rounded-xl px-3 py-2 text-[13px] text-muted hover:bg-raised"
        onClick={() => set({ dockCollapsed: !dockCollapsed })} aria-label={dockCollapsed ? "Expand dock" : "Collapse dock"}>
        {dockCollapsed ? <ChevronsRight className="h-4 w-4" /> : <><ChevronsLeft className="h-4 w-4" /> Collapse</>}
      </button>
    </nav>
  );
}

function DockItem({ to, name, icon: Icon, collapsed, end }: { to: string; name: string; icon: any; collapsed: boolean; end?: boolean }) {
  return (
    <NavLink to={to} end={end ?? to === "/chain"} title={collapsed ? name : undefined}
      className={({ isActive }) => `flex items-center gap-3 rounded-xl px-3 py-2.5 text-[14px] font-medium transition-colors ${isActive ? "bg-accent/15 text-accent" : "text-muted hover:bg-raised hover:text-ink"}`}>
      <Icon className="h-5 w-5 shrink-0" aria-hidden />
      {!collapsed && <span className="truncate">{name}</span>}
    </NavLink>
  );
}

function BottomTabs() {
  return (
    <nav aria-label="Tabs" className="frost fixed inset-x-0 bottom-0 z-40 flex border-t border-line pb-[env(safe-area-inset-bottom)] md:hidden">
      {TABS.map((t) => (
        <NavLink key={t.to} to={t.to} end={t.to === "/"}
          className={({ isActive }) => `flex flex-1 flex-col items-center gap-0.5 py-2 text-[11px] font-semibold ${isActive ? "text-accent" : "text-muted"}`}>
          <t.icon className="h-5 w-5" aria-hidden />{t.name}
        </NavLink>
      ))}
    </nav>
  );
}

function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<Instrument[]>([]);
  const [sel, setSel] = useState(0);
  const nav = useNavigate();
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) { setQ(""); setSel(0); setTimeout(() => inputRef.current?.focus(), 0); } }, [open]);
  useEffect(() => {
    if (!q.trim()) { setHits([]); return; }
    const t = setTimeout(() => api<Instrument[]>(`/api/search?q=${encodeURIComponent(q)}&limit=12`).then(setHits).catch(() => setHits([])), 120);
    return () => clearTimeout(t);
  }, [q]);
  const pages = useMemo(() => [{ to: "/", name: "Home" }, ...APPS].filter((a) => a.name.toLowerCase().includes(q.toLowerCase())), [q]);
  const items = [
    ...pages.map((p) => ({ label: p.name, hint: "Page", go: () => nav(p.to) })),
    ...hits.flatMap((i) => {
      const crypto = i.exchange === "BINANCE";
      const out = [{ label: i.instrument_id, hint: `Chart · ${i.kind} · ${i.update_style}`, go: () => nav(`${crypto ? "/crypto" : ""}/charts?i=${encodeURIComponent(i.instrument_id)}`) }];
      if (i.kind !== "index") out.push({ label: i.instrument_id, hint: "Market depth", go: () => nav(`${crypto ? "/crypto" : ""}/depth?i=${encodeURIComponent(i.instrument_id)}`) });
      return out;
    }),
  ];
  if (!open) return null;
  const run = (i: number) => { items[i]?.go(); onClose(); };
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-black/50 p-4 pt-[12vh]" onClick={onClose} role="dialog" aria-modal="true" aria-label="Command palette">
      <div className="panel page-in w-full max-w-xl overflow-hidden" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-3 border-b border-line px-4">
          <Search className="h-5 w-5 text-muted" aria-hidden />
          <input ref={inputRef} value={q} onChange={(e) => { setQ(e.target.value); setSel(0); }} placeholder="Type a page or a symbol (NIFTY, RELIANCE, BTCUSDT…)"
            aria-label="Search" className="h-14 flex-1 bg-transparent text-[16px] outline-none"
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(items.length - 1, s + 1)); }
              if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(0, s - 1)); }
              if (e.key === "Enter") run(sel);
              if (e.key === "Escape") onClose();
            }} />
        </div>
        <ul className="max-h-[50vh] overflow-y-auto p-2" role="listbox">
          {items.map((it, i) => (
            <li key={i} role="option" aria-selected={i === sel}>
              <button onMouseEnter={() => setSel(i)} onClick={() => run(i)}
                className={`flex w-full items-center justify-between rounded-lg px-3 py-2.5 text-left ${i === sel ? "bg-accent/15" : ""}`}>
                <span className="num truncate text-[14px]">{it.label}</span><span className="ml-3 shrink-0 text-[12px] text-muted">{it.hint}</span>
              </button>
            </li>
          ))}
          {!items.length && <li className="px-3 py-6 text-center text-sm text-muted">No matches</li>}
        </ul>
      </div>
    </div>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  const [palette, setPalette] = useState(false);
  const full = useView((v) => v.full);
  const loc = useLocation();
  const home = loc.pathname === "/";
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setPalette((p) => !p); } };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, []);
  return (
    <div className="flex min-h-full" style={{ ["--tabbar" as any]: full ? "0px" : "60px" }}>
      {!home && !full && <Dock />}
      <div className="flex min-w-0 flex-1 flex-col">
        <ConnBanner />
        <main key={loc.pathname} className={`page-in min-w-0 flex-1 ${home ? "" : full ? "px-2 pb-2 md:px-3" : `px-3 pb-24 md:px-6 md:pb-8 ${loc.pathname.endsWith("/chain") ? "" : "pt-3 md:pt-6"}`}`}>{children}</main>
      </div>
      {!full && <BottomTabs />}
      <CommandPalette open={palette} onClose={() => setPalette(false)} />
    </div>
  );
}
