import { expect, test, type Page } from "@playwright/test";
import { ApiPacer } from "./support/api-pacer";
import { apiUrl, GUEST_AI_PROJECT, IN_CI, RUN_AI } from "./support/env";
import { Guards, reserveLocalGuestSignIn } from "./support/guards";
import { maskedFailureScreenshot } from "./support/masked-screenshot";
import { goBackAndSettle, goTo, settle } from "./support/nav";
import { PageChecks } from "./support/page-checks";

// Wording from retailinsight-web (origin/main 6424112). If Lovable changes a label, update the
// text here; never change the website from this repository.

const STARTERS = [
  "What are my total sales?",
  "Top 10 products by revenue",
  "Show weekly sales over time",
  "Compare this month with last month",
  "Which day of the week sells best?",
  "Are there unusual sales days?",
  "What is our profit margin?",
];

const tryDemo = (page: Page) =>
  page.getByRole("button", { name: /^Try the demo/ }).filter({ visible: true }).first();

// On failure, one screenshot with user IDs, emails, tokens and inputs covered (guest pages only).
test.afterEach(async ({ page }, testInfo) => {
  await maskedFailureScreenshot(page, testInfo);
});

test("API and database are healthy", async ({ request }, testInfo) => {
  test.skip(testInfo.project.name !== "chromium", "Checked once per run");
  test.setTimeout(3 * 60_000);
  const response = await request.get(`${apiUrl()}/health/db`, { timeout: 120_000 });
  expect(response.status(), "GET /health/db").toBe(200);
});

test("landing page loads", async ({ page }) => {
  test.setTimeout(3 * 60_000);
  const guards = new Guards({ maxGuestSignIns: 0, allowAi: false });
  await guards.install(page);
  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(tryDemo(page)).toBeVisible({ timeout: 60_000 });
  expect(guards.violations, "Safety guard").toEqual([]);
});

test("guest journey", async ({ page }, testInfo) => {
  if (testInfo.retry > 0 || testInfo.repeatEachIndex > 0) {
    throw new Error("Refused: a repeat would create another guest account. Run the journey once per browser.");
  }
  const allowAi = RUN_AI && testInfo.project.name === GUEST_AI_PROJECT;
  const guards = new Guards({ maxGuestSignIns: 1, allowAi });
  await guards.install(page);
  const pacer = new ApiPacer(page, "guest");
  const checks = new PageChecks(page, testInfo);
  const origin = new URL(testInfo.project.use.baseURL ?? process.env.DEMO_URL ?? "").origin;

  try {
    await test.step("Landing page", async () => {
      await pacer.step("landing");
      await page.goto("/");
      await expect(tryDemo(page)).toBeVisible({ timeout: 60_000 });
      await checks.check("Landing");
    });

    await test.step("Try the demo", async () => {
      if (!IN_CI) reserveLocalGuestSignIn();
      await pacer.step("try the demo");
      await tryDemo(page).click();
      const tooMany = page.getByText("Many people are trying the demo right now");
      await expect(page.getByRole("heading", { name: "What would you like to know?" }).or(tooMany)).toBeVisible({
        timeout: 90_000,
      });
      if (await tooMany.isVisible()) {
        throw new Error("Supabase refused the guest sign-in (429): too many guests from this address this hour. Not a website fault; wait an hour.");
      }
      await expect(page).toHaveURL(/\/analyst(?:[?#]|$)/);
      await expect(page.getByRole("complementary", { name: "Guest demo notice" })).toBeVisible();
    });

    await test.step("AI Analyst", async () => {
      await expect(page.getByRole("textbox", { name: "Ask a question about your sales data" })).toBeVisible();
      for (const name of STARTERS) await expect(page.getByRole("button", { name, exact: true })).toBeVisible();
      await checks.check("AI Analyst");
      if (allowAi) {
        await pacer.beforeWrite();
        await page.getByRole("button", { name: "What are my total sales?", exact: true }).click();
        await expect(page.getByText("How this was calculated").first()).toBeVisible({ timeout: 150_000 });
        await checks.check("AI Analyst (answer)");
      }
    });

    await test.step("Dashboard", async () => {
      await pacer.step("dashboard");
      await goTo(page, "Dashboard");
      await expect(page.getByRole("heading", { level: 1, name: "Welcome to the demo" })).toBeVisible();
      await expect(page.getByRole("heading", { name: "Getting started" })).toBeVisible();
      await expect(page.getByRole("heading", { name: "Your data story" })).toBeVisible();
      await expect(page.getByRole("button", { name: "Upload dataset" })).toHaveCount(0);
      await checks.check("Dashboard");
    });

    await test.step("Data: sample dataset", async () => {
      await pacer.step("data list");
      await goTo(page, "Data");
      await expect(page.getByRole("heading", { level: 1, name: "Data" })).toBeVisible();
      await expect(page.getByText("Sample", { exact: true }).first()).toBeVisible();
      await expect(page.getByRole("button", { name: "Upload dataset" })).toHaveCount(0);
      await checks.check("Data");

      await pacer.step("dataset overview");
      await page.locator('a[href*="/data/"][href*="tab=overview"]').first().click();
      await expect(page.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
      await expect(page.getByText(/Guests can explore the sample dataset/).first()).toBeVisible();
      await expect(page.getByRole("button", { name: "Preview changes" })).toBeDisabled();
      await checks.check("Data › Overview");

      await pacer.step("dataset preview");
      await page.getByRole("tab", { name: "Preview" }).click();
      await expect(page.getByText(/^Showing the first/)).toBeVisible();
      await checks.check("Data › Preview");

      await pacer.step("dataset columns");
      await page.getByRole("tab", { name: "Columns" }).click();
      await expect(page.getByText(/Guests can view these columns but can.t change them/)).toBeVisible();
      await checks.check("Data › Columns");

      await pacer.step("dataset versions");
      await page.getByRole("tab", { name: "Versions" }).click();
      await expect(page.getByRole("tab", { name: "Versions" })).toHaveAttribute("aria-selected", "true");
      await expect(page.getByRole("button", { name: /^Make version \d+ current$/ })).toHaveCount(0);
      await checks.check("Data › Versions");
    });

    await test.step("Insights", async () => {
      await pacer.step("insights");
      await goTo(page, "Insights");
      await expect(page.getByRole("heading", { level: 1, name: "Insights" })).toBeVisible();
      await checks.check("Insights");
    });

    await test.step("Settings", async () => {
      await pacer.step("settings");
      await goTo(page, "Settings");
      await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
      await expect(page.getByRole("heading", { name: "Backend connection" })).toBeVisible();
      await expect(page.getByText(/Guest demo/).first()).toBeVisible();
      await checks.check("Settings");
    });

    await test.step("Leave demo", async () => {
      await pacer.step("leave demo");
      await page.getByRole("button", { name: "Leave demo" }).filter({ visible: true }).first().click();
      const dialog = page.getByRole("alertdialog", { name: "Leave the demo?" });
      await dialog.getByRole("button", { name: "Leave demo" }).click();
      await expect(page).toHaveURL(new RegExp(`^${escape(origin)}/(?:[?#].*)?$`), { timeout: 60_000 });
      await expect(tryDemo(page)).toBeVisible({ timeout: 60_000 });
      const leftover = await page.evaluate(() =>
        Object.keys(localStorage).filter((k) => /^sb-.+-auth-token$/.test(k) || /^retailinsight[.:]/.test(k)),
      );
      expect(leftover, "session and app keys left in localStorage after leaving").toEqual([]);
    });

    await test.step("Back does not return to the demo", async () => {
      // Back can land on an app page that then redirects to sign-in, and WebKit reports Back as
      // done before that redirect: wait until the address stops changing before going on.
      const settled = await goBackAndSettle(page);
      expect(settled, "address after Back").toMatch(
        new RegExp(`^${escape(origin)}/(?:sign-in(?:\\?.*)?|\\?demoEnded=true|)$`),
      );
      await expect(page.getByRole("complementary", { name: "Guest demo notice" })).toHaveCount(0);
      await expect(page.getByRole("button", { name: "Leave demo" })).toHaveCount(0);
      await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);

      // "/dashboard" itself redirects to sign-in, which could interrupt a goto that waits for
      // "load": wait for the commit, then for the redirect to finish.
      await page.goto("/dashboard", { waitUntil: "commit" });
      await settle(page);
      await expect(page).toHaveURL(/\/sign-in(?:[?#]|$)/, { timeout: 30_000 });
      await checks.check("Sign in (after leaving)");
    });
  } finally {
    await checks.save();
    await pacer.finish(testInfo);
    expect.soft(guards.violations, "Safety guard").toEqual([]);
  }
});

function escape(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
