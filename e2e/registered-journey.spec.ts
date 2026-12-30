import { readFileSync } from "node:fs";
import { expect, test, type Browser, type Locator, type Page } from "@playwright/test";
import { ApiPacer } from "./support/api-pacer";
import { CreatedByThisRun } from "./support/cleanup";
import { hasCredentials, IN_CI, RUN_AI } from "./support/env";
import { Guards } from "./support/guards";
import { goBackAndSettle, goTo } from "./support/nav";
import { PageChecks } from "./support/page-checks";
import { runTag, smallMessyCsv } from "./support/upload-file";

// The owner's registered journey: runs only on the owner's PC, in the installed Edge, when
// E2E_EMAIL and E2E_PASSWORD are set (never in CI). The credentials are never printed, never put
// in a step title and never written to a file; this run writes no screenshots, traces or results
// file. It deletes only the dataset and insight it created, by the ids it captured.

test("registered journey", async ({ page, browser }, testInfo) => {
  test.skip(!hasCredentials() || IN_CI, "Set E2E_EMAIL and E2E_PASSWORD on the owner's PC to run this journey");
  test.setTimeout(20 * 60_000);
  if (testInfo.retry > 0 || testInfo.repeatEachIndex > 0) throw new Error("Refused: run the registered journey once.");

  const tag = runTag();
  const created = new CreatedByThisRun(tag);
  const guards = new Guards({ maxGuestSignIns: 0, allowAi: RUN_AI });
  await guards.install(page);
  const pacer = new ApiPacer(page, "registered");
  const checks = new PageChecks(page, testInfo);
  const toast = (text: string | RegExp) => page.getByText(text).first();
  // The page content. The top bar (outside <main>) has the dataset switcher, which keeps showing
  // this run's tag, so checks that something is gone look only inside <main>.
  const main = page.getByRole("main");
  testInfo.annotations.push({ type: "run tag", description: tag });

  try {
    await test.step("Sign in", async () => {
      await pacer.step("sign in");
      await signIn(page);
      await checks.check("Dashboard");
    });

    await test.step("Upload a small messy file", async () => {
      await pacer.step("data list");
      await goTo(page, "Data");
      await checks.check("Data");
      await pacer.step("upload");
      await page.getByRole("button", { name: "Upload dataset" }).click();
      const uploaded = page.waitForResponse(
        (r) => r.request().method() === "POST" && new URL(r.url()).pathname.endsWith("/api/datasets"),
        { timeout: 180_000 },
      );
      created.uploadStarted = true;
      await page.locator('input[type="file"]').setInputFiles(smallMessyCsv(tag));
      const response = await uploaded;
      if (response.status() === 201) {
        const body: unknown = await response.json();
        const id = (body as { dataset_id?: unknown }).dataset_id;
        if (typeof id === "string") created.add("dataset", id);
      }
      await expect(page).toHaveURL(/\/data\/[^/?]+\?tab=columns/, { timeout: 180_000 });
      // Ids come only from this run's own create response, never from the page address.
      expect(response.status(), "upload status").toBe(201);
      expect(created.has("dataset"), "the upload response named the new dataset").toBe(true);
    });

    await test.step("Columns: needs cleaning", async () => {
      await pacer.step("columns (needs cleaning)");
      await expect(page.getByRole("tab", { name: "Columns" })).toHaveAttribute("aria-selected", "true");
      await expect(page.getByText(/needs? cleaning first/).first()).toBeVisible();
      await expect(page.getByText("Needs cleaning", { exact: true }).first()).toBeVisible();
      await checks.check("Data › Columns (needs cleaning)");
      await page.getByRole("button", { name: "Go to Clean data" }).first().click();
      await expect(page.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "true");
    });

    await test.step("Clean into version 2", async () => {
      await pacer.step("clean preview");
      await page.getByRole("button", { name: "Preview changes" }).click();
      await expect(page.getByRole("heading", { name: "Preview of changes" })).toBeVisible({ timeout: 120_000 });
      await checks.check("Data › Overview (cleaning preview)");
      const consents = page.locator('[id^="clean-acknowledge-"]');
      for (let i = 0; i < (await consents.count()); i += 1) {
        const box = consents.nth(i);
        if ((await box.getAttribute("aria-checked")) !== "true") await box.click();
      }
      await pacer.step("clean apply");
      await page.getByRole("button", { name: "Apply and create version 2" }).click();
      await page.getByRole("alertdialog").getByRole("button", { name: "Apply", exact: true }).click();
      await expect(toast("Version 2 is now active. Version 1 is kept.")).toBeVisible({ timeout: 180_000 });
    });

    await test.step("Columns: confirm and save", async () => {
      await pacer.step("columns (confirm)");
      await page.getByRole("tab", { name: "Columns" }).click();
      await expect(page.getByRole("tab", { name: "Columns" })).toHaveAttribute("aria-selected", "true");
      // Wait for the columns to load before deciding anything: "Save column definitions" and
      // the summary line appear only once the column list is there.
      const save = main.getByRole("button", { name: "Save column definitions" });
      await expect(main.getByText("Loading columns…")).toHaveCount(0, { timeout: 60_000 });
      await expect(save).toBeVisible({ timeout: 60_000 });
      await expect(
        main.getByText(/All columns are confirmed\.|needs? your confirmation\.|needs? cleaning first\./).first(),
      ).toBeVisible();
      await expect(main.getByRole("listitem").first()).toBeVisible();
      const confirmAll = main.getByRole("button", { name: "Confirm all suggestions" });
      let confirmed = false;
      if ((await confirmAll.count()) > 0 && (await confirmAll.isEnabled())) {
        await confirmAll.click();
        confirmed = true;
      }
      if (confirmed) {
        // Confirming changes the drafts, so Save must become available.
        await expect(save, "Save after Confirm all suggestions").toBeEnabled({ timeout: 10_000 });
      }
      if (await save.isEnabled()) {
        await save.click();
        await expect(toast("Column definitions saved")).toBeVisible({ timeout: 60_000 });
      } else {
        testInfo.annotations.push({
          type: "note",
          description: "Columns loaded; no suggestion to confirm and nothing to save after cleaning.",
        });
      }
      await checks.check("Data › Columns (after cleaning)");
    });

    if (RUN_AI) {
      await test.step("Ask, export CSV, save and delete an insight", async () => {
        await pacer.step("analyst");
        await goTo(page, "AI Analyst");
        await expect(page.getByRole("combobox", { name: "Active dataset" })).toContainText(tag);
        await checks.check("AI Analyst");
        await pacer.beforeWrite();
        const box = page.getByRole("textbox", { name: "Ask a question about your sales data" });
        await box.fill("What are my total sales?");
        await box.press("Enter");
        await expect(page.getByText("How this was calculated").first()).toBeVisible({ timeout: 150_000 });
        await checks.check("AI Analyst (answer)");

        const download = page.waitForEvent("download", { timeout: 60_000 });
        await page.getByRole("button", { name: "Export CSV" }).first().click();
        const file = await download;
        expect(file.suggestedFilename().toLowerCase().endsWith(".csv"), "export file name ends in .csv").toBe(true);
        const csv = readFileSync(await file.path(), "utf-8");
        expect(csv.length > 0 && csv.includes(tag), "the export names this run's dataset").toBe(true);

        await pacer.beforeWrite();
        await page.getByRole("button", { name: "Save as insight" }).first().click();
        const dialog = page.getByRole("dialog", { name: "Save as insight" });
        await dialog.getByLabel("Title").fill(tag);
        const saved = page.waitForResponse(
          (r) => r.request().method() === "POST" && new URL(r.url()).pathname.endsWith("/api/insights"),
        );
        await dialog.getByRole("button", { name: "Save", exact: true }).click();
        const insight = await saved;
        const insightId = ((await insight.json()) as { id?: unknown }).id;
        if (typeof insightId === "string") created.add("insight", insightId);
        expect([200, 201], "save insight status").toContain(insight.status());
        await expect(toast(/^(Saved to Insights\.|Already in your Insights\.)$/)).toBeVisible();

        await pacer.step("insights");
        await goTo(page, "Insights");
        await checks.check("Insights");
        const card = main.locator("article").filter({ hasText: tag });
        await expect(card).toHaveCount(1);
        await card.getByRole("button", { name: "Delete", exact: true }).click();
        const removed = page.waitForResponse(
          (r) => r.request().method() === "DELETE" && /\/api\/insights\/[^/]+$/.test(new URL(r.url()).pathname),
        );
        await page.getByRole("alertdialog", { name: "Delete this insight?" }).getByRole("button", { name: "Delete" }).click();
        const removedStatus = (await removed).status();
        expect(removedStatus, "insight delete status").toBe(204);
        if (typeof insightId === "string") created.markDeleted("insight", insightId);
        // The insight's card is gone (the dataset switcher in the top bar still names the tag).
        await expect(card).toHaveCount(0);
      });
    } else {
      testInfo.annotations.push({
        type: "skipped without RUN_AI_QUESTION=1",
        description: "question, Export CSV (needs an answer), save and delete an insight",
      });
    }

    await test.step("Versions: make version 1 current", async () => {
      await pacer.step("data list (versions)");
      await goTo(page, "Data");
      await main.getByRole("link", { name: tag, exact: true }).click();
      await pacer.step("versions");
      await page.getByRole("tab", { name: "Versions" }).click();
      await checks.check("Data › Versions");
      await page.getByRole("button", { name: "Make version 1 current" }).click();
      await page.getByRole("alertdialog", { name: "Make version 1 current?" }).getByRole("button", { name: "Make current" }).click();
      await expect(page.getByRole("button", { name: "Make version 2 current" })).toBeVisible({ timeout: 60_000 });
      await expect(page.getByRole("button", { name: "Make version 1 current" })).toHaveCount(0);
    });

    await test.step("Delete the dataset", async () => {
      await pacer.step("delete dataset");
      await goTo(page, "Data");
      await main.getByRole("button", { name: `Delete ${tag}`, exact: true }).click();
      const removed = page.waitForResponse(
        (r) => r.request().method() === "DELETE" && /\/api\/datasets\/[^/]+$/.test(new URL(r.url()).pathname),
        { timeout: 120_000 },
      );
      await page.getByRole("alertdialog").getByRole("button", { name: "Delete", exact: true }).click();
      const response = await removed;
      expect(response.status(), "dataset delete status").toBe(204);
      const id = new URL(response.url()).pathname.split("/").pop();
      if (id) created.markDeleted("dataset", id);
      // The dataset's row in the list is gone (checked inside <main>, not the top bar).
      await expect(main.getByRole("link", { name: tag, exact: true })).toHaveCount(0);
      await expect(main.getByRole("button", { name: `Delete ${tag}`, exact: true })).toHaveCount(0);
    });

    await test.step("Sign out", async () => {
      await pacer.step("sign out");
      await page.getByRole("button", { name: "Sign out" }).filter({ visible: true }).first().click();
      await expect(page).toHaveURL(/\/sign-in(?:[?#]|$)/, { timeout: 60_000 });
      // Back may land on an app page that redirects to sign-in; wait for that to finish.
      await goBackAndSettle(page);
      await expect(page.getByRole("navigation", { name: "Main" })).toHaveCount(0);
      await expect(page.getByRole("button", { name: "Sign out" })).toHaveCount(0);
      await checks.check("Sign in (after signing out)");
    });
  } finally {
    await clearPassword(page);
    const problems = await cleanUp(page, browser, created);
    await checks.save();
    await pacer.finish(testInfo);
    expect.soft(guards.violations, "Safety guard").toEqual([]);
    expect.soft(problems, "Cleanup").toEqual([]);
  }
});

/** Deletes what is left from this run; signs in again in a fresh context if the page is unusable. */
async function cleanUp(page: Page, browser: Browser, created: CreatedByThisRun): Promise<string[]> {
  if (created.pending().length === 0 && !(created.uploadStarted && !created.has("dataset"))) return [];
  try {
    if (!page.isClosed()) {
      const site = new URL(process.env.DEMO_URL ?? "").origin;
      if (!page.url().startsWith(site)) await page.goto("/dashboard");
      if (await hasSession(page)) return await created.deletePending(page);
    }
  } catch {
    // Fall through to a fresh context.
  }
  const context = await browser.newContext({ baseURL: process.env.DEMO_URL });
  try {
    const fresh = await context.newPage();
    await signIn(fresh);
    return await created.deletePending(fresh);
  } catch {
    return [`Cleanup could not sign in again. Check Data for "${created.tag}" and delete it by hand.`];
  } finally {
    await context.close();
  }
}

async function hasSession(page: Page): Promise<boolean> {
  try {
    return await page.evaluate(() => Object.keys(localStorage).some((k) => /^sb-.+-auth-token$/.test(k)));
  } catch {
    return false;
  }
}

/** Signs in through the form. The values are set inside the page so no step title holds them. */
async function signIn(page: Page): Promise<void> {
  await page.goto("/sign-in");
  try {
    await setValue(page.getByLabel("Email", { exact: true }), process.env.E2E_EMAIL ?? "");
    await setValue(page.getByLabel("Password", { exact: true }), process.env.E2E_PASSWORD ?? "");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page).toHaveURL(/\/dashboard(?:[?#]|$)/, { timeout: 60_000 });
  } finally {
    await clearPassword(page);
  }
  const needsProfile = page.getByText("Set up your business");
  await expect(page.getByRole("heading", { level: 1 }).or(needsProfile).first()).toBeVisible({ timeout: 60_000 });
  if (await needsProfile.isVisible()) {
    throw new Error("The E2E account needs a business profile first (this test never creates one).");
  }
}

async function setValue(input: Locator, value: string): Promise<void> {
  await input.evaluate((el, v) => {
    const field = el as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
    setter?.call(field, v);
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }, value);
}

/** Empties any password field still on the page (so no later snapshot could hold it). */
async function clearPassword(page: Page): Promise<void> {
  if (page.isClosed()) return;
  try {
    await page.evaluate(() => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      for (const field of document.querySelectorAll<HTMLInputElement>('input[type="password"]')) {
        setter?.call(field, "");
        field.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
  } catch {
    // The page may be navigating; nothing to clear then.
  }
}
