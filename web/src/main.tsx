import { QueryClientProvider } from "@tanstack/react-query";
import { lazy, StrictMode, Suspense, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { Shell } from "./components/Shell";
import { Skeleton } from "./components/ui";
import "./index.css";
import { api, queryClient } from "./lib/api";
import { live } from "./lib/live";
import { applyTheme, usePrefs } from "./lib/store";
import DesktopPage from "./pages/Desktop";

const OptionChain = lazy(() => import("./pages/OptionChain"));
const Settings = lazy(() => import("./pages/Settings"));
const Compare = lazy(() => import("./pages/Compare"));
const OrderFlow = lazy(() => import("./pages/OrderFlow"));
const HistoryChain = lazy(() => import("./pages/History").then((m) => ({ default: m.HistoryChain })));
const HistoryFlow = lazy(() => import("./pages/History").then((m) => ({ default: m.HistoryFlow })));
const TrueDataChain = lazy(() => import("./pages/History").then((m) => ({ default: m.TrueDataChain })));
const TrueDataFlow = lazy(() => import("./pages/History").then((m) => ({ default: m.TrueDataFlow })));
const AlgoTest = lazy(() => import("./pages/AlgoTest"));
const TrueDataAlgo = lazy(() => import("./pages/AlgoTest").then((m) => ({ default: m.TrueDataAlgoPage })));
const SRStrategy = lazy(() => import("./pages/AlgoTest").then((m) => ({ default: m.SRStrategyPage })));
const Arbitrage = lazy(() => import("./pages/Arbitrage"));

function AuthGate() {
  const [need, setNeed] = useState(false);
  const [key, setKey] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => {
    const h = () => setNeed(true);
    window.addEventListener("auth-required", h);
    return () => window.removeEventListener("auth-required", h);
  }, []);
  if (!need) return null;
  return (
    <div className="fixed inset-0 z-[60] grid place-items-center bg-black/60 p-4" role="dialog" aria-modal="true" aria-label="Sign in">
      <form className="panel w-full max-w-sm space-y-3 p-6" onSubmit={(e) => {
        e.preventDefault();
        api("/api/login", { method: "POST", body: JSON.stringify({ key }) }).then(() => location.reload()).catch((x) => setErr(x.message));
      }}>
        <h2 className="text-[18px] font-semibold">Password required</h2>
        <p className="text-[13px] text-muted">Enter the password to view this desk.</p>
        <input autoFocus type="password" className="field w-full" value={key} onChange={(e) => setKey(e.target.value)} aria-label="Password" />
        {err && <div className="text-[13px] text-down">{err}</div>}
        <button className="btn w-full justify-center">Sign in</button>
      </form>
    </div>
  );
}

function App() {
  const theme = usePrefs((p) => p.theme);
  useEffect(() => {
    applyTheme(theme);
    const mq = matchMedia("(prefers-color-scheme: dark)");
    const h = () => usePrefs.getState().theme === "system" && applyTheme("system");
    mq.addEventListener("change", h);
    return () => mq.removeEventListener("change", h);
  }, [theme]);
  useEffect(() => { live.connect(); }, []);
  return (
    <BrowserRouter>
      <Shell>
        <Suspense fallback={<Skeleton rows={8} />}>
          <Routes>
            <Route path="/" element={<DesktopPage />} />
            <Route path="/chain" element={<OptionChain />} />
            <Route path="/orderflow" element={<OrderFlow />} />
            <Route path="/history/chain" element={<HistoryChain />} />
            <Route path="/history/orderflow" element={<HistoryFlow />} />
            <Route path="/truedata/chain" element={<TrueDataChain />} />
            <Route path="/truedata/orderflow" element={<TrueDataFlow />} />
            <Route path="/algo" element={<AlgoTest />} />
            <Route path="/algo-truedata" element={<TrueDataAlgo />} />
            <Route path="/algo-sr" element={<SRStrategy />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="/compare" element={<Compare />} />
            <Route path="/arbitrage" element={<Arbitrage />} />
            <Route path="*" element={<DesktopPage />} />
          </Routes>
        </Suspense>
      </Shell>
      <AuthGate />
    </BrowserRouter>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}><App /></QueryClientProvider>
  </StrictMode>,
);

if ("serviceWorker" in navigator && import.meta.env.PROD) navigator.serviceWorker.register("/sw.js").catch(() => {});
