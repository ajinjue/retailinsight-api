// Offline browser checks (npm run selfcheck): in CI these run on Chromium, Firefox and WebKit,
// locally in the installed Edge. Every page is served from inside the test; nothing goes online.
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { goBackAndSettle } from "./support/nav";

// Playwright issues #43967 / #44135: in the Firefox build of Playwright 1.65 (r1572) an axe scan
// followed by a lookup by role or label on a page that uses aria-labelledby crashed the page
// ("Page crashed"). The live journey does exactly this (axe on Landing, then "Try the demo"). This
// proves the pinned browser build does not crash on that pattern, so a crash in the live run is
// worth reporting.
test("axe scan then role and label lookups on aria-labelledby regions does not crash the browser", async ({ page }) => {
  let crashed = false;
  page.on("crash", () => {
    crashed = true;
  });
  await page.setContent(
    '<!doctype html><html lang="en"><title>t</title><main><section aria-labelledby="t"><h1 id="t">Sign in</h1>' +
      '<label for="p">Password</label><input id="p" type="password"><button type="button">Try the demo</button>' +
      '</section><div aria-labelledby="missing"></div></main></html>',
  );
  await new AxeBuilder({ page }).analyze();
  await page.getByRole("button", { name: "Try the demo" }).click({ trial: true });
  expect(await page.getByLabel("Password").count()).toBe(1);
  await new AxeBuilder({ page }).analyze();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  expect(crashed).toBe(false);
});

// The live WebKit failure: Back landed on an app page whose redirect to sign-in came after Back
// had returned, and the next goto was interrupted by it.
test("Back waits for a redirect that starts after the page has loaded", async ({ page }) => {
  const html = (script = "") =>
    `<!doctype html><html lang="en"><title>t</title><main><h1>page</h1></main><script>${script}</script></html>`;
  await page.context().route("**/*", (r) => {
    const u = new URL(r.request().url());
    if (u.pathname === "/insights") {
      return r.fulfill({
        contentType: "text/html",
        body: html(
          'addEventListener("pageshow", () => { if (sessionStorage.getItem("left")) setTimeout(() => location.replace("/sign-in?redirect=%2Finsights"), 800); });',
        ),
      });
    }
    return r.fulfill({ contentType: "text/html", body: html() });
  });
  await page.goto("https://selfcheck.invalid/insights");
  await page.goto("https://selfcheck.invalid/");
  await page.evaluate(() => sessionStorage.setItem("left", "1"));

  const settled = await goBackAndSettle(page);
  expect(new URL(settled).pathname).toBe("/sign-in");
  // Control: the next navigation is no longer interrupted.
  await page.goto("https://selfcheck.invalid/dashboard");
  expect(new URL(page.url()).pathname).toBe("/dashboard");
});

test("control: without waiting, Back returns before the redirect", async ({ page }) => {
  await page.context().route("**/*", (r) => {
    const u = new URL(r.request().url());
    const script =
      u.pathname === "/insights"
        ? 'addEventListener("pageshow", () => { if (sessionStorage.getItem("left")) setTimeout(() => location.replace("/sign-in"), 800); });'
        : "";
    return r.fulfill({ contentType: "text/html", body: `<!doctype html><title>t</title><script>${script}</script>` });
  });
  await page.goto("https://selfcheck.invalid/insights");
  await page.goto("https://selfcheck.invalid/");
  await page.evaluate(() => sessionStorage.setItem("left", "1"));
  await page.goBack();
  // The race the helper exists for: right after Back the address is still the app page.
  expect(new URL(page.url()).pathname).toBe("/insights");
  await expect(page).toHaveURL(/\/sign-in$/);
});
