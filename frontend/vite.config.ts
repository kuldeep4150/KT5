import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const api = process.env.KT5_API ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    // same-origin in the browser: no CORS needed in development
    proxy: {
      "/api": { target: api },
      "/ws": { target: api.replace(/^http/, "ws"), ws: true },
    },
  },
});
