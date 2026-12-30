// Checks run on every page and tab: console errors, horizontal scrolling at 360 px, and axe
// (WCAG 2.0/2.1 A and AA). Problems found are website findings for Lovable: they are recorded
// with page, browser and severity, fail the test softly when serious or critical, and are never
// hidden by an allowlist (one owner-approved exception below, still counted). Recorded text is
// redacted; page text itself is never recorded.
//
// Also recorded, to explain console errors such as "status of 400": every failed request
// (method, status and a safe address: ids, query values and tokens removed), and, if the test
// browser crashes, the step it crashed after and the runner's memory (browser-<project>.json).
import { writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import type { Page, Request, Response, TestInfo } from "@playwright/test";
import { expect } from "@playwright/test";
import { apiUrl } from "./env";
import { redact } from "./redact.cjs";
import { safeAddress } from "./safe-address";

export type Severity = "critical" | "serious" | "moderate" | "minor";

export type Finding = {
  page: string;
  browser: string;
  kind: "accessibility" | "console" | "layout" | "request";
  rule: string;
  severity: Severity;
  description: string;
  selectors: string[];
};

const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const NARROW = { width: 360, height: 740 };

/**
 * The only allowlisted console message (owner-approved 2026-12-30): Firefox rejects Cloudflare's
 * own bot-management cookie on every file the CDN serves. It is not the website's code. Matched
 * exactly; still counted in the findings (severity minor) and in an annotation.
 */
export const ALLOWED_CONSOLE: { id: string; text: RegExp; description: string }[] = [
  {
    id: "cloudflare-cf_bm-cookie",
    text: /^(?:\[JavaScript Error: ")?Cookie “__cf_bm” has been rejected for invalid domain\.(?:" \{file: "[^"]*" line: \d+\}\])?$/,
    description: "Firefox rejected Cloudflare's \"__cf_bm\" cookie (CDN, not the website's code)",
  },
];

export function allowedConsole(text: string): string | undefined {
  return ALLOWED_CONSOLE.find((a) => a.text.test(text))?.id;
}

type CrashInfo = { afterCheck: string; route: string; at: string; freeMemoryMB: number };

export class PageChecks {
  readonly findings: Finding[] = [];
  private consoleErrors: string[] = [];
  private failedRequests: string[] = [];
  private allowlisted = 0;
  private lastCheck = "(before the first check)";
  private crash: CrashInfo | null = null;
  private readonly memory: { check: string; freeMB: number; totalMB: number }[] = [];
  private readonly api = apiUrl();

  constructor(
    private readonly page: Page,
    private readonly testInfo: TestInfo,
    /** Only the offline self-check turns this off, to inspect the findings themselves. */
    private readonly failOnSerious = true,
  ) {
    page.on("console", (m) => {
      if (m.type() === "error") this.consoleErrors.push(m.text());
    });
    page.on("pageerror", (e) => this.consoleErrors.push(`Uncaught: ${e.name}: ${e.message}`));
    page.on("response", (r) => this.onResponse(r));
    page.on("requestfailed", (r) => this.onRequestFailed(r));
    page.on("crash", () => {
      this.crash = {
        afterCheck: this.lastCheck,
        route: this.safeRoute(),
        at: new Date().toISOString(),
        freeMemoryMB: Math.round(os.freemem() / 2 ** 20),
      };
    });
  }

  private onResponse(response: Response): void {
    const status = response.status();
    if (status < 400) return;
    // A 429 from our API is the test going too fast; the pacer reports it, never as a finding.
    if (status === 429 && response.url().startsWith(`${this.api}/`)) return;
    this.failedRequests.push(`${response.request().method()} ${status} ${safeAddress(response.url())}`);
  }

  private onRequestFailed(request: Request): void {
    const reason = (request.failure()?.errorText ?? "failed").replace(/[^A-Za-z0-9_:. -]/g, "").slice(0, 60);
    this.failedRequests.push(`${request.method()} no response (${reason}) ${safeAddress(request.url())}`);
  }

  private safeRoute(): string {
    try {
      return this.route();
    } catch {
      return "(unknown)";
    }
  }

  private get browser(): string {
    return this.testInfo.project.name;
  }

  /** The current route with ids replaced, e.g. /data/:id?tab=columns */
  private route(): string {
    const url = new URL(this.page.url());
    return redact(`${url.pathname}${url.search}`).replace(/\[redacted:uuid\]/g, ":id");
  }

  /** Runs every check on the page as it is now. `label` names the page in findings. */
  async check(label: string): Promise<void> {
    await this.page.waitForLoadState("domcontentloaded");
    const where = `${label} (${this.route()})`;
    const before = this.findings.length;
    this.lastCheck = label;
    this.memory.push({
      check: label,
      freeMB: Math.round(os.freemem() / 2 ** 20),
      totalMB: Math.round(os.totalmem() / 2 ** 20),
    });

    await this.checkAxe(where);
    await this.checkNarrow(where);
    // Console errors since the previous check, including any raised while resizing.
    await this.page.waitForTimeout(250);
    this.flushConsole(where);
    // Failed requests since the previous check, in order, so a console "status of 400" can be
    // matched to its request. Moderate: the console error (if any) is the blocking finding.
    for (const line of this.failedRequests.splice(0)) {
      this.findings.push({
        page: where,
        browser: this.browser,
        kind: "request",
        rule: "failed-request",
        severity: "moderate",
        description: line,
        selectors: [],
      });
    }

    if (!this.failOnSerious) return;
    const blocking = this.findings.slice(before).filter((f) => f.severity === "serious" || f.severity === "critical");
    expect
      .soft(
        blocking.map((f) => `${f.severity} ${f.kind} ${f.rule}`),
        `Website findings on ${where} (details in findings-${this.browser}.json)`,
      )
      .toEqual([]);
  }

  private flushConsole(where: string): void {
    const allowed = new Map<string, number>();
    for (const text of this.consoleErrors.splice(0)) {
      const id = allowedConsole(text);
      if (id) {
        allowed.set(id, (allowed.get(id) ?? 0) + 1);
        continue;
      }
      this.findings.push({
        page: where,
        browser: this.browser,
        kind: "console",
        rule: "console-error",
        severity: "serious",
        description: redact(text).slice(0, 300),
        selectors: [],
      });
    }
    for (const [id, count] of allowed) {
      this.allowlisted += count;
      this.findings.push({
        page: where,
        browser: this.browser,
        kind: "console",
        rule: `allowlisted:${id}`,
        severity: "minor",
        description: `${ALLOWED_CONSOLE.find((a) => a.id === id)?.description ?? id}: ${count} time(s)`,
        selectors: [],
      });
    }
  }

  private async checkAxe(where: string): Promise<void> {
    const results = await new AxeBuilder({ page: this.page }).withTags(AXE_TAGS).analyze();
    for (const v of results.violations) {
      this.findings.push({
        page: where,
        browser: this.browser,
        kind: "accessibility",
        rule: v.id,
        severity: (v.impact ?? "minor") as Severity,
        description: redact(v.help),
        selectors: v.nodes.slice(0, 5).map((n) => redact(n.target.map(String).join(" "))),
      });
    }
  }

  /** Resizes to 360 px without reloading, measures, and restores the original size. */
  private async checkNarrow(where: string): Promise<void> {
    const original = this.page.viewportSize();
    await this.page.setViewportSize(NARROW);
    await this.page.waitForTimeout(400);
    const result = await this.page.evaluate(() => {
      const doc = document.documentElement;
      const width = window.innerWidth;
      const overflow = doc.scrollWidth - width;
      if (overflow <= 1) return { overflow, offenders: [] as string[] };
      const describe = (el: Element): string => {
        const id = el.id ? `#${el.id}` : "";
        const cls =
          typeof el.className === "string" && el.className.trim()
            ? `.${el.className.trim().split(/\s+/).slice(0, 3).join(".")}`
            : "";
        return `${el.tagName.toLowerCase()}${id}${cls}`;
      };
      const wide = [...document.body.querySelectorAll("*")]
        .map((el) => ({ el, right: el.getBoundingClientRect().right }))
        .filter((x) => x.right > width + 1)
        .sort((a, b) => b.right - a.right)
        .slice(0, 5)
        .map((x) => `${describe(x.el)} (right edge ${Math.round(x.right)} px)`);
      return { overflow, offenders: wide };
    });
    if (original) await this.page.setViewportSize(original);
    if (result.overflow > 1) {
      this.findings.push({
        page: where,
        browser: this.browser,
        kind: "layout",
        rule: "horizontal-scroll-360px",
        severity: "serious",
        description: `The page scrolls sideways by ${result.overflow} px at 360 px wide.`,
        selectors: result.offenders.map((s) => redact(s)),
      });
    }
  }

  /** Writes test-results/findings-<browser>[-<suffix>].json (redacted) and attaches it. */
  async save(suffix = ""): Promise<void> {
    // Anything logged after the last check (for example just before a failure).
    this.flushConsole(`after ${this.lastCheck}`);
    for (const line of this.failedRequests.splice(0)) {
      this.findings.push({
        page: `after ${this.lastCheck}`,
        browser: this.browser,
        kind: "request",
        rule: "failed-request",
        severity: "moderate",
        description: line,
        selectors: [],
      });
    }
    await this.saveBrowserInfo(suffix);
    const name = `findings-${this.browser}${suffix ? `-${suffix}` : ""}.json`;
    const file = path.join(this.testInfo.project.outputDir, name);
    writeFileSync(file, `${redact(JSON.stringify(this.findings, null, 2))}\n`, { encoding: "utf-8" });
    await this.testInfo.attach(name, { path: file, contentType: "application/json" });
    const bySeverity = this.findings.reduce<Record<string, number>>((acc, f) => {
      acc[f.severity] = (acc[f.severity] ?? 0) + 1;
      return acc;
    }, {});
    this.testInfo.annotations.push({
      type: "website findings",
      description: this.findings.length ? JSON.stringify(bySeverity) : "none",
    });
    if (this.allowlisted > 0) {
      this.testInfo.annotations.push({ type: "allowlisted console messages", description: String(this.allowlisted) });
    }
  }

  /** browser-<project>.json: browser version, crash details if any, and the runner's free memory per check. */
  private async saveBrowserInfo(suffix: string): Promise<void> {
    const name = `browser-${this.browser}${suffix ? `-${suffix}` : ""}.json`;
    const file = path.join(this.testInfo.project.outputDir, name);
    const info = {
      browser: this.browser,
      version: this.page.context().browser()?.version() ?? "unknown",
      runner: { platform: os.platform(), cpus: os.cpus().length, totalMB: Math.round(os.totalmem() / 2 ** 20) },
      crash: this.crash,
      memory: this.memory,
    };
    writeFileSync(file, `${redact(JSON.stringify(info, null, 2))}\n`, { encoding: "utf-8" });
    await this.testInfo.attach(name, { path: file, contentType: "application/json" });
    if (this.crash) {
      this.testInfo.annotations.push({
        type: "test browser crashed",
        description: `${info.version}, after the "${this.crash.afterCheck}" check on ${this.crash.route}; runner free memory ${this.crash.freeMemoryMB} MB (details in ${name})`,
      });
    }
  }
}
