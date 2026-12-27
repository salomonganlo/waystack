import { defineConfig, devices } from "@playwright/test";

const PORT = 8011;
const CI = Boolean(process.env.CI);
// On your own machine, the Chrome it has. In CI the whole Chromium, not Playwright's smaller
// headless one: `back.spec.ts` needs what a real browser does.
const browser = { channel: CI ? "chromium" : "chrome" };

export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  forbidOnly: CI,
  retries: CI ? 1 : 0,
  workers: 4,
  reporter: "list",
  use: { baseURL: `http://127.0.0.1:${PORT}/app/`, trace: "retain-on-failure" },
  // Every test runs on a wide and on a narrow screen.
  projects: [
    { name: "wide", use: { ...devices["Desktop Chrome"], ...browser } },
    {
      name: "narrow",
      use: { ...devices["Desktop Chrome"], ...browser, viewport: { width: 375, height: 800 } },
    },
  ],
  // The built website on the real app, with a new empty database. No AI, search, GitHub or Sentry
  // call leaves this machine, whatever keys it has: the AI is off, and the others go to a local port
  // where nothing answers. Search needs a key too, or an env file's would be used: an empty
  // setting counts as unset.
  webServer: {
    command: `rm -f waystack-e2e.db* && uv run fastapi run app/main.py --host 127.0.0.1 --port ${PORT}`,
    cwd: "..",
    url: `http://127.0.0.1:${PORT}/app/`,
    reuseExistingServer: false,
    env: {
      APP_MODE: "local",
      DATABASE_URL: "sqlite:///waystack-e2e.db",
      SESSION_SECRET: "test-key",
      SESSION_HTTPS_ONLY: "false",
      AI_OUTAGE: "true",
      TAVILY_API_KEY: "test-key",
      TAVILY_API_URL: "http://127.0.0.1:9",
      GITHUB_API_URL: "http://127.0.0.1:9",
      LANGSMITH_TRACING: "false",
      SENTRY_DSN: "http://test-key@127.0.0.1:9/1",
    },
  },
});
