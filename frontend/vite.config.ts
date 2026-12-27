import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The app that `make dev` starts beside this server, unless you run it elsewhere.
const APP = process.env.APP_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  base: "/app/",
  plugins: [react(), tailwindcss()],
  // No file inside another as a data: address: the hosted site's content policy refuses those.
  build: { assetsInlineLimit: 0 },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    // Everything outside /app is FastAPI's: the API, and the pages and sign-in the website links
    // to. The browser sees one address, so the session cookie and the CSRF check work as usual.
    proxy: { "^/(?!app(?:/|$))": APP },
  },
  test: { include: ["src/**/*.test.ts"] },
});
