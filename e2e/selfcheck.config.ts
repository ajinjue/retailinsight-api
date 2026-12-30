import { defineConfig } from "@playwright/test";

// Offline self-check of the safety guards, the pacer and redaction (npm run selfcheck). Every
// request is answered inside the browser, so it creates no guest, asks nothing and needs no
// network. Locally it uses the installed Edge; CI runs it on the downloaded Chromium before the
// live journeys.
export default defineConfig({
  testDir: ".",
  testMatch: /selfcheck\.spec\.ts/,
  workers: 1,
  retries: 0,
  reporter: [["./reporters/safe-reporter.ts"]],
  outputDir: "test-results/selfcheck",
  use: { channel: process.env.CI ? undefined : "msedge", headless: true },
});
