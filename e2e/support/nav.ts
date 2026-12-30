import type { Page } from "@playwright/test";
import { expect } from "@playwright/test";

export type NavLabel = "Dashboard" | "Data" | "AI Analyst" | "Insights" | "Business Profile" | "Settings";

const PATHS: Record<NavLabel, RegExp> = {
  Dashboard: /\/dashboard(?:[?#]|$)/,
  Data: /\/data(?:[?#]|$)/,
  "AI Analyst": /\/analyst(?:[?#]|$)/,
  Insights: /\/insights(?:[?#]|$)/,
  "Business Profile": /\/business-profile(?:[?#]|$)/,
  Settings: /\/settings(?:[?#]|$)/,
};

/**
 * Uses the website's own navigation: the sidebar (nav "Main") from 768 px, otherwise the
 * "Open navigation" sheet, the way a phone user would.
 */
export async function goTo(page: Page, label: NavLabel): Promise<void> {
  const opener = page.getByRole("button", { name: "Open navigation" });
  if (await opener.isVisible()) {
    await opener.click();
    const sheet = page.getByRole("dialog");
    await sheet.getByRole("link", { name: label, exact: true }).click();
    if (await sheet.isVisible()) await page.keyboard.press("Escape");
    await expect(sheet).toBeHidden();
  } else {
    await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: label, exact: true }).click();
  }
  await expect(page).toHaveURL(PATHS[label]);
}

/**
 * Goes Back and waits until the address has stopped changing (Back can land on a protected page
 * that then redirects to sign-in, and WebKit reports Back as done before that redirect). Returns
 * the settled address. The address must stay the same for `quietMs` in a row.
 */
export async function goBackAndSettle(page: Page, quietMs = 2_000, timeoutMs = 30_000): Promise<string> {
  await page.goBack();
  return settle(page, quietMs, timeoutMs);
}

export async function settle(page: Page, quietMs = 2_000, timeoutMs = 30_000): Promise<string> {
  const end = Date.now() + timeoutMs;
  let last = page.url();
  let since = Date.now();
  while (Date.now() < end) {
    await page.waitForTimeout(200);
    const now = page.url();
    if (now !== last) {
      last = now;
      since = Date.now();
    } else if (Date.now() - since >= quietMs) {
      await page.waitForLoadState("domcontentloaded");
      if (page.url() === now) return now;
      last = page.url();
      since = Date.now();
    }
  }
  throw new Error(`The address kept changing for ${Math.round(timeoutMs / 1000)} s after Back.`);
}
