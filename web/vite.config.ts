import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { defineConfig } from "vite";

const api = process.env.API_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    allowedHosts: ["sb-vvtj90hxeekr.vercel.run"],
    proxy: {
      "/api/orderflow/stream": { target: api.replace(/^http/, "ws"), ws: true },
      "/api": api,
      "/metrics": api,
      "/live": { target: api.replace(/^http/, "ws"), ws: true },
    },
  },
  build: {
    outDir: "dist", sourcemap: false, chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        // libraries change rarely: own long-cached files, so app updates don't re-download them
        manualChunks: (id: string) => {
          if (!id.includes("node_modules")) return undefined;
          if (id.includes("lightweight-charts")) return "charts";
          if (/react-dom|react-router|scheduler|[\/]react[\/]/.test(id)) return "react";
          if (id.includes("@tanstack/react-table") || id.includes("@tanstack/table-core")) return "table";   // Recorder page only
          if (id.includes("@tanstack")) return "tanstack";
          return "vendor";
        },
      },
    },
  },
  test: { environment: "node", include: ["src/**/*.test.ts"] },
} as any);
