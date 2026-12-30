import { defineConfig, devices } from "@playwright/test";

// Offline self-check of the safety guards, the pacer, redaction and the browser workarounds
// (npm run selfcheck). Every request is answered inside the browser, so it creates no guest, asks
// nothing and needs no network. Locally it uses the installed Edge only; CI runs everything on the
// downloaded Chromium and the browser checks on Firefox and WebKit too, before the live journeys.
const browserChecks = /selfcheck-browser\.spec\.ts/;
const all = /selfcheck(?:-browser)?\.spec\.ts/;

export default defineConfig({
  testDir: ".",
  workers: 1,
  retries: 0,
  reporter: [["./reporters/safe-reporter.ts"]],
  outputDir: "test-results/selfcheck",
  use: { headless: true },
  projects: process.env.CI
    ? [
        { name: "chromium", testMatch: all, use: { ...devices["Desktop Chrome"] } },
        { name: "firefox", testMatch: browserChecks, use: { ...devices["Desktop Firefox"] } },
        { name: "webkit", testMatch: browserChecks, use: { ...devices["Desktop Safari"] } },
      ]
    : [{ name: "edge", testMatch: all, use: { ...devices["Desktop Edge"], channel: "msedge" } }],
});
