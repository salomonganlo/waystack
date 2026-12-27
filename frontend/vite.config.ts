import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// The app that `make dev` starts beside this server, unless you run it elsewhere.
const APP = process.env.APP_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // No file inside another as a data: address: the hosted site's content policy refuses those.
  build: { assetsInlineLimit: 0 },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    // FastAPI's own addresses: the API and its description, signing in and out, the download, and
    // `/app`, where the website was. The browser sees one address, so the session cookie and the
    // CSRF check work as usual.
    proxy: {
      "^/(api|auth|app|docs|redoc|openapi\\.json|account/(export|sign-out-everywhere))(?=[/?]|$)":
        APP,
    },
  },
  test: { include: ["src/**/*.test.ts"] },
});
