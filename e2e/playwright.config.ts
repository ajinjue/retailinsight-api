import { defineConfig, devices, type PlaywrightTestConfig } from "@playwright/test";

// Browser and device check of the live website (step 7.5). Nothing here is deployed (the
// container smoke test keeps e2e/ out of the image). See e2e/README.md for how and where each
// journey runs.
//
// The repository is public, so nothing this suite prints or writes may hold a token, a user ID,
// an email or the account's password:
// - no traces, videos or Playwright screenshots (traces record network bodies with tokens);
// - no page snapshot in error-context files (PLAYWRIGHT_NO_COPY_PROMPT), and the scan deletes
//   those files anyway;
// - console output only through the redacting reporter; `npm run scan` redacts and checks every
//   file afterwards.
process.env.PLAYWRIGHT_NO_COPY_PROMPT = "1";

const inCI = Boolean(process.env.CI);
const anyCredential = Boolean(process.env.E2E_EMAIL) || Boolean(process.env.E2E_PASSWORD);
if (inCI && anyCredential) {
  throw new Error("The registered journey never runs in CI: E2E_EMAIL and E2E_PASSWORD must be empty there.");
}
const registered = Boolean(process.env.E2E_EMAIL) && Boolean(process.env.E2E_PASSWORD);
// Local guest debugging only; traces hold the guest's tokens, so never in CI or with credentials.
const trace = process.env.E2E_TRACE === "1" && !inCI && !anyCredential ? "retain-on-failure" : "off";

const reporter: PlaywrightTestConfig["reporter"] = [["./reporters/safe-reporter.ts"]];
// The JSON results (redacted by the scan) are for guest runs only: a registered run writes no
// results file at all.
if (!anyCredential) reporter.push(["json", { outputFile: "results.json" }]);

const guest = { testMatch: /guest-journey\.spec\.ts/ };

export default defineConfig({
  testDir: ".",
  outputDir: "test-results",
  globalSetup: "./global-setup.ts",
  // One browser at a time, one test at a time, and never a retry: a retry would create another
  // guest account (Supabase allows 10 anonymous sign-ins per hour per IP address).
  workers: 1,
  fullyParallel: false,
  retries: 0,
  // Each journey paces itself under the API rate limits, so it needs minutes, not seconds.
  timeout: 15 * 60_000,
  globalTimeout: 45 * 60_000,
  expect: { timeout: 20_000 },
  reporter,
  use: {
    baseURL: process.env.DEMO_URL,
    actionTimeout: 60_000,
    navigationTimeout: 60_000,
    // page.route cannot see service-worker requests; blocking them keeps the guards complete.
    serviceWorkers: "block",
    trace,
    screenshot: "off",
    video: "off",
  },
  projects: [
    { name: "chromium", ...guest, use: { ...devices["Desktop Chrome"] } },
    { name: "firefox", ...guest, use: { ...devices["Desktop Firefox"] } },
    { name: "webkit", ...guest, use: { ...devices["Desktop Safari"] } },
    { name: "iphone", ...guest, use: { ...devices["iPhone 13"] } },
    { name: "pixel", ...guest, use: { ...devices["Pixel 7"] } },
    // The owner's account, on the owner's PC only, in the installed Edge (no browser download).
    ...(registered && !inCI
      ? [
          {
            name: "registered",
            testMatch: /registered-journey\.spec\.ts/,
            use: { ...devices["Desktop Edge"], channel: "msedge" },
          },
        ]
      : []),
  ],
});
