import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "src") } },
  server: { port: 5410, strictPort: true, proxy: { "/api": { target: process.env.API_URL ?? "http://localhost:8410", ws: true } } },
  build: { chunkSizeWarningLimit: 900, rollupOptions: { output: { manualChunks: { charts: ["recharts"], flow: ["@xyflow/react"] } } } },
});
