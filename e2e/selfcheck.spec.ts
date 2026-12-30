// Offline self-check (npm run selfcheck): proves the guards block what they must, the pacer
// waits before the API would refuse, and redaction removes ids, tokens and emails.
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, existsSync, readFileSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { ApiPacer } from "./support/api-pacer";
import { apiUrl } from "./support/env";
import { Guards } from "./support/guards";
import { allowedConsole, PageChecks } from "./support/page-checks";
import { findLeaks, redact } from "./support/redact.cjs";
import { safeAddress } from "./support/safe-address";

test("guards block a second guest and unapproved conversations", async ({ page }) => {
  const seen: string[] = [];
  await page.context().route("**/*", (r) => { seen.push(`${r.request().method()} ${new URL(r.request().url()).pathname}`); return r.fulfill({ status: 200, body: "{}" }); });
  const guards = new Guards({ maxGuestSignIns: 1, allowAi: false });
  await guards.install(page);
  await page.goto("https://selfcheck.invalid/");
  const api = apiUrl();
  const results = await page.evaluate(async (api) => {
    const post = (u: string) => fetch(u, { method: "POST" }).then(() => "ok", () => "blocked");
    return [
      await post("https://x.supabase.co/auth/v1/signup"),
      await post("https://x.supabase.co/auth/v1/signup"),
      await post(`${api}/api/conversations`),
      await post(`${api}/api/conversations/0b7f1c2e-1234-4abc-9def-0123456789ab/messages/stream`),
      await fetch(`${api}/api/conversations`).then(() => "ok", () => "blocked"),
    ];
  }, api);
  expect(results).toEqual(["ok", "blocked", "blocked", "blocked", "ok"]);
  expect(guards.guestSignIns).toBe(1);
  expect(guards.violations.length).toBe(3);
  expect(seen.filter((s) => s.includes("signup")).length).toBe(1);
  expect(seen.some((s) => s.startsWith("POST /api/conversations"))).toBe(false);
});

test("guards allow exactly one conversation and one question with the flag", async ({ page }) => {
  await page.context().route("**/*", (r) => r.fulfill({ status: 200, body: "{}" }));
  const guards = new Guards({ maxGuestSignIns: 0, allowAi: true });
  await guards.install(page);
  await page.goto("https://selfcheck.invalid/");
  const results = await page.evaluate(async (api) => {
    const post = (u: string) => fetch(u, { method: "POST" }).then(() => "ok", () => "blocked");
    const q = `${api}/api/conversations/0b7f1c2e-1234-4abc-9def-0123456789ab/messages`;
    return [await post(`${api}/api/conversations`), await post(`${api}/api/conversations`), await post(q), await post(q), await post("https://x.supabase.co/auth/v1/signup")];
  }, apiUrl());
  expect(results).toEqual(["ok", "blocked", "ok", "blocked", "blocked"]);
});

test("pacer waits before the guest bucket runs out", async ({ page }) => {
  await page.context().route("**/*", (r) => r.fulfill({ status: 200, body: "{}", headers: { "access-control-allow-origin": "*" } }));
  const pacer = new ApiPacer(page, "guest");
  await page.goto("https://selfcheck.invalid/");
  await page.evaluate(async (api) => { for (let i = 0; i < 20; i++) await fetch(`${api}/api/datasets`); }, apiUrl());
  const t0 = Date.now();
  await pacer.step("after 20 reads");
  const waited = Date.now() - t0;
  // 24 - 20 = 4 left, needs 12: about 8 / 0.4 = 20 s minus refill during the fetches.
  expect(waited).toBeGreaterThan(10_000);
  expect(waited).toBeLessThan(25_000);
});

test("redaction of a reporter-style error", () => {
  const msg = 'Expected URL "https://x/data/0b7f1c2e-1234-4abc-9def-0123456789ab" got Bearer abcdefgh12345678 for a@b.example';
  const out = redact(msg);
  expect(out).not.toMatch(/0b7f1c2e|abcdefgh1234|a@b\.example/);
});

test("guards block bypass shapes: trailing and doubled slashes, query strings, another host", async ({ page }) => {
  await page.context().route("**/*", (r) => r.fulfill({ status: 200, body: "{}" }));
  const guards = new Guards({ maxGuestSignIns: 0, allowAi: false });
  await guards.install(page);
  await page.goto("https://selfcheck.invalid/");
  const results = await page.evaluate(async (api) => {
    const post = (u: string) => fetch(u, { method: "POST" }).then(() => "ok", () => "blocked");
    const id = "0b7f1c2e-1234-4abc-9def-0123456789ab";
    return [
      await post(`${api}/api/conversations/`),
      await post(`${api}//api/conversations`),
      await post(`${api}/api/conversations?x=1`),
      await post(`${api}/api/conversations/${id}/messages/`),
      await post(`${api}/api/conversations/${id}/other`),
      await post(`https://other-api.invalid/api/conversations/${id}/messages`),
      await post("https://selfcheck.invalid/api/server-function"),
      await post("https://x.supabase.co/auth/v1/signup?redirect=1"),
    ];
  }, apiUrl());
  expect(results).toEqual(["blocked", "blocked", "blocked", "blocked", "blocked", "blocked", "ok", "blocked"]);
});

test("redaction: URL-encoded token keys and account secrets in JSON form", () => {
  expect(redact("refresh_token%22%3A%22abcdefgh12%22")).not.toContain("abcdefgh12");
  expect(redact("refresh_token%3Dabcdefgh12&x=1")).not.toContain("abcdefgh12");
  const before = { e: process.env.E2E_EMAIL, p: process.env.E2E_PASSWORD };
  process.env.E2E_EMAIL = "owner.example@example.org";
  process.env.E2E_PASSWORD = 'Pa"ss\word#1';
  try {
    const text = `${JSON.stringify({ email: process.env.E2E_EMAIL, pw: process.env.E2E_PASSWORD })} ${encodeURIComponent(process.env.E2E_PASSWORD)}`;
    const out = redact(text);
    expect(findLeaks(out)).toEqual([]);
    expect(out).not.toMatch(/Pa"|word#1|owner.example/);
  } finally {
    if (before.e === undefined) delete process.env.E2E_EMAIL; else process.env.E2E_EMAIL = before.e;
    if (before.p === undefined) delete process.env.E2E_PASSWORD; else process.env.E2E_PASSWORD = before.p;
  }
});

test("scan: deletes forbidden files, redacts text, and purges when a leak survives", () => {
  const scan = path.resolve(__dirname, "scan-artifacts.mjs");
  const root = mkdtempSync(path.join(os.tmpdir(), "e2e-scan-"));
  const ok = path.join(root, "ok");
  mkdirSync(path.join(ok, "sub"), { recursive: true });
  writeFileSync(path.join(ok, "a.json"), '{"user":"0b7f1c2e-1234-4abc-9def-0123456789ab","access_token":"eyJhbGciOi.eyJzdWIiOi.abcdefghij"}');
  writeFileSync(path.join(ok, "sub", "error-context.md"), "page text");
  writeFileSync(path.join(ok, "sub", "trace.zip"), "zip");
  writeFileSync(path.join(ok, "sub", "blob.bin"), "bin");
  const first = spawnSync(process.execPath, [scan, ok], { encoding: "utf-8" });
  expect(first.status).toBe(0);
  expect(readFileSync(path.join(ok, "a.json"), "utf-8")).not.toMatch(/0b7f1c2e|eyJhbGciOi/);
  for (const f of ["error-context.md", "trace.zip", "blob.bin"]) expect(existsSync(path.join(ok, "sub", f))).toBe(false);

  // A secret the redaction does not know (no env) but the check does: simulated by a PNG holding a JWT.
  const bad = path.join(root, "bad");
  mkdirSync(bad);
  writeFileSync(path.join(bad, "shot.png"), "PNG eyJhbGciOiJIUzI1.eyJzdWIiOiJ4In0.abcdefghij1234");
  const second = spawnSync(process.execPath, [scan, bad], { encoding: "utf-8" });
  expect(second.status).toBe(1);
  expect(existsSync(bad)).toBe(false);
  expect(`${second.stdout}${second.stderr}`).not.toContain("eyJhbGciOiJIUzI1");
});

test("failed-request addresses keep method and status but drop ids, query values and tokens", () => {
  const id = "0b7f1c2e-1234-4abc-9def-0123456789ab";
  const out = safeAddress(
    `https://abc.supabase.co/rest/v1/analysis_runs?select=id,status&analysis_run_id=eq.${id}&access_token=eyJhbGciOi.eyJzdWIiOi.abcdefghij#frag`,
  );
  expect(out).toBe("https://abc.supabase.co/rest/v1/analysis_runs?select=*&analysis_run_id=*&access_token=*");
  expect(safeAddress(`https://api.invalid/api/datasets/${id}/versions/3?x=a@b.example`)).toBe(
    "https://api.invalid/api/datasets/:id/versions/:n?x=*",
  );
  expect(safeAddress(`https://a.invalid/u/${"x".repeat(41)}`)).toBe("https://a.invalid/u/:long");
  expect(safeAddress("not a url")).toBe("[unreadable address]");
  expect(findLeaks(out)).toEqual([]);
});

test("console allowlist matches only the exact Cloudflare __cf_bm message", () => {
  const exact = 'Cookie “__cf_bm” has been rejected for invalid domain.';
  expect(allowedConsole(exact)).toBe("cloudflare-cf_bm-cookie");
  expect(
    allowedConsole(`[JavaScript Error: "${exact}" {file: "https://retailinsight-web.lovable.app/assets/a-B1.js" line: 0}]`),
  ).toBe("cloudflare-cf_bm-cookie");
  // Near misses stay website findings.
  for (const other of [
    'Cookie “session” has been rejected for invalid domain.',
    'Cookie “__cf_bm” has been rejected because it is in a cross-site context.',
    `${exact} Uncaught TypeError: x is undefined`,
    'Failed to load resource: the server responded with a status of 400 ()',
  ]) {
    expect(allowedConsole(other), other).toBeUndefined();
  }
});

test("page checks record failed requests safely and count the allowlisted cookie message", async ({ page }, testInfo) => {
  const id = "0b7f1c2e-1234-4abc-9def-0123456789ab";
  await page.context().route("**/*", (r) => {
    const u = new URL(r.request().url());
    if (u.pathname.startsWith("/rest/")) return r.fulfill({ status: 400, body: "{}", headers: { "access-control-allow-origin": "*" } });
    return r.fulfill({ status: 200, contentType: "text/html", body: "<!doctype html><html lang=en><title>t</title><main><h1>ok</h1></main>" });
  });
  const checks = new PageChecks(page, testInfo, false);
  await page.goto("https://selfcheck.invalid/");
  await page.evaluate(async (id) => {
    await fetch(`https://abc.supabase.co/rest/v1/analysis_runs?analysis_run_id=eq.${id}`).catch(() => undefined);
    console.error('[JavaScript Error: "Cookie “__cf_bm” has been rejected for invalid domain." {file: "https://selfcheck.invalid/a.js" line: 0}]');
  }, id);
  await checks.check("Selfcheck");
  const requests = checks.findings.filter((f) => f.kind === "request");
  expect(requests.map((f) => f.description)).toEqual(["GET 400 https://abc.supabase.co/rest/v1/analysis_runs?analysis_run_id=*"]);
  const allowed = checks.findings.filter((f) => f.rule === "allowlisted:cloudflare-cf_bm-cookie");
  expect(allowed.map((f) => f.severity)).toEqual(["minor"]);
  expect(allowed[0]?.description).toContain("1 time(s)");
  // The browser's own console line for the 400 stays a serious website finding, next to the
  // request it belongs to.
  const consoleErrors = checks.findings.filter((f) => f.rule === "console-error");
  expect(consoleErrors.map((f) => f.description).join(" ")).toContain("400");
  expect(JSON.stringify(checks.findings)).not.toContain(id);
});
