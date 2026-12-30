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
