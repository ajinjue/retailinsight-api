// Checks run on every page and tab: console errors, horizontal scrolling at 360 px, and axe
// (WCAG 2.0/2.1 A and AA). Problems found are website findings for Lovable: they are recorded
// with page, browser and severity, fail the test softly when serious or critical, and are never
// hidden by an allowlist. Recorded text is redacted; page text itself is never recorded.
import { writeFileSync } from "node:fs";
import path from "node:path";
import AxeBuilder from "@axe-core/playwright";
import type { Page, TestInfo } from "@playwright/test";
import { expect } from "@playwright/test";
import { redact } from "./redact.cjs";

export type Severity = "critical" | "serious" | "moderate" | "minor";

export type Finding = {
  page: string;
  browser: string;
  kind: "accessibility" | "console" | "layout";
  rule: string;
  severity: Severity;
  description: string;
  selectors: string[];
};

const AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const NARROW = { width: 360, height: 740 };

export class PageChecks {
  readonly findings: Finding[] = [];
  private consoleErrors: string[] = [];

  constructor(
    private readonly page: Page,
    private readonly testInfo: TestInfo,
  ) {
    page.on("console", (m) => {
      if (m.type() === "error") this.consoleErrors.push(m.text());
    });
    page.on("pageerror", (e) => this.consoleErrors.push(`Uncaught: ${e.name}: ${e.message}`));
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

    await this.checkAxe(where);
    await this.checkNarrow(where);
    // Console errors since the previous check, including any raised while resizing.
    await this.page.waitForTimeout(250);
    for (const text of this.consoleErrors.splice(0)) {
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

    const blocking = this.findings.slice(before).filter((f) => f.severity === "serious" || f.severity === "critical");
    expect
      .soft(
        blocking.map((f) => `${f.severity} ${f.kind} ${f.rule}`),
        `Website findings on ${where} (details in findings-${this.browser}.json)`,
      )
      .toEqual([]);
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
  }
}
