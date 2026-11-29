/// <reference lib="webworker" />
// Fetches and parses large JSON responses off the main thread.
self.onmessage = async (e: MessageEvent<{ id: number; url: string }>) => {
  const { id, url } = e.data;
  try {
    const r = await fetch(url, { credentials: "same-origin" });
    if (!r.ok) {
      let msg = r.statusText;
      try { msg = (await r.json()).detail ?? msg; } catch { /* ignore */ }
      (self as any).postMessage({ id, error: String(msg), status: r.status });
      return;
    }
    const data = JSON.parse(await r.text());
    (self as any).postMessage({ id, data });
  } catch (err) {
    (self as any).postMessage({ id, error: String(err) });
  }
};
