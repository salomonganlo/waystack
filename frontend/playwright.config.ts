import { defineConfig, devices } from "@playwright/test";

const PORT = 8011;
const CI = Boolean(process.env.CI);
// On your own machine, the Chrome it has. In CI the whole Chromium, not Playwright's smaller
// headless one: `back.spec.ts` needs what a real browser does.
const browser = { channel: CI ? "chromium" : "chrome" };
// The invented public names of `tests/website_sites.py`, which are all this machine.
const SITES = ["waystack.example.com", "auth.example.com", "down.example.com"]
  .map((name) => `MAP ${name}:443 127.0.0.1:8012`)
  .join(", ");

// No AI, search, GitHub or Sentry call leaves this machine, whatever keys it has: the AI is off, and
// the others go to a local port where nothing answers. Search needs a key too, or an env file's
// would be used: an empty setting counts as unset.
const SERVER_ENV = {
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
};

export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  forbidOnly: CI,
  retries: CI ? 1 : 0,
  workers: 4,
  reporter: "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}/app/`,
    trace: "retain-on-failure",
    launchOptions: { args: [`--host-resolver-rules=${SITES}`] },
  },
  // Every test runs on a wide and on a narrow screen.
  projects: [
    { name: "wide", use: { ...devices["Desktop Chrome"], ...browser } },
    {
      name: "narrow",
      use: { ...devices["Desktop Chrome"], ...browser, viewport: { width: 375, height: 800 } },
    },
  ],
  webServer: [
    // The built website on the real app, with a new empty database.
    {
      command: `rm -f waystack-e2e.db* && uv run fastapi run app/main.py --host 127.0.0.1 --port ${PORT}`,
      cwd: "..",
      url: `http://127.0.0.1:${PORT}/app/`,
      reuseExistingServer: false,
      env: SERVER_ENV,
    },
    // The hosted site with an invented sign-in service, and local mode with an invented job
    // market and AI: `tests/website_sites.py` says which name is what.
    {
      command: "npm --prefix frontend run build:parts && uv run python -m tests.website_sites",
      cwd: "..",
      url: "https://127.0.0.1:8012/app/",
      ignoreHTTPSErrors: true,
      reuseExistingServer: false,
      env: SERVER_ENV,
    },
  ],
});
