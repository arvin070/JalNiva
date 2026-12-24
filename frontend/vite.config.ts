import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// In Docker the API is reachable as http://backend:8000; locally on localhost.
const apiTarget = process.env.VITE_API_PROXY_TARGET ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: "0.0.0.0",
    port: 5173,
    // Same-origin calls from the browser; avoids CORS in development.
    proxy: {
      "/api": { target: apiTarget, changeOrigin: true },
      "/health": { target: apiTarget, changeOrigin: true },
    },
    // Polling only when explicitly enabled (bind mounts on some Docker setups).
    watch: process.env.CHOKIDAR_USEPOLLING === "true" ? { usePolling: true, interval: 500 } : undefined,
  },
  test: {
    environment: "node",
    include: ["src/**/*.test.ts"],
  },
});
