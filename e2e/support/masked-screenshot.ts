// Playwright's own failure screenshots are off: the repository is public and the Settings page
// shows the user ID. This takes one screenshot on failure with every element whose text looks
// like a user ID, an email or a token covered, for guest projects only.
import type { Page, TestInfo } from "@playwright/test";
import { MASK_SOURCES } from "./redact.cjs";

export async function maskedFailureScreenshot(page: Page, testInfo: TestInfo): Promise<void> {
  if (testInfo.status === testInfo.expectedStatus || page.isClosed()) return;
  // Pages that show the account itself (user ID, email) are never photographed.
  if (/\/(settings|business-profile)(?:[/?#]|$)/.test(page.url())) return;
  try {
    const masks = MASK_SOURCES.map((source) => page.getByText(new RegExp(source, "i")));
    // Inputs keep their value outside the text, so cover them all.
    masks.push(page.locator("input, textarea"));
    const file = testInfo.outputPath("failure-masked.png");
    await page.screenshot({ path: file, mask: masks, maskColor: "#000000", timeout: 15_000 });
    await testInfo.attach("failure-masked.png", { path: file, contentType: "image/png" });
  } catch {
    // A screenshot is a convenience; its failure must not hide the real error.
  }
}
