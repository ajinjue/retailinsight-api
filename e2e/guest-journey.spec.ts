import { expect, test } from "@playwright/test";

// Selectors use the visible text from the Build Guide's Lovable prompts. If your wording differs,
// update the regular expressions here rather than changing the app.
const tryDemo = (page) =>
  page.getByRole("button", { name: /try the demo/i }).or(page.getByRole("link", { name: /try the demo/i }));

test("API and database are healthy", async ({ request, browserName }) => {
  test.skip(browserName !== "chromium" || !process.env.API_URL, "Checked once per run, when API_URL is set");
  const response = await request.get(`${process.env.API_URL}/health/db`);
  expect(response.ok()).toBeTruthy();
});

test("landing page loads", async ({ page }) => {
  await page.goto("/");
  await expect(tryDemo(page).first()).toBeVisible();
});

test("guest can open the AI analyst on the demo dataset", async ({ page }) => {
  await page.goto("/");
  await tryDemo(page).first().click();
  await expect(page.getByText(/guest demo/i).first()).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText(/total sales/i).first()).toBeVisible();
});

test("guest gets a computed answer with its calculation", async ({ page }) => {
  test.skip(process.env.RUN_AI_QUESTION !== "1", "Costs API tokens: run by hand with ask_ai_question");
  await page.goto("/");
  await tryDemo(page).first().click();
  await page.getByText(/what are my total sales/i).first().click();
  await expect(page.getByText(/how this was calculated/i).first()).toBeVisible({ timeout: 90_000 });
});
