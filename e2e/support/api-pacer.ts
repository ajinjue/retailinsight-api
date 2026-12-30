// Counts the website's /api requests and paces the journey so it stays under the API's
// per-user rate limits (app/config.py, app/ratelimit.py: token buckets per user).
//
//   all /api requests  guest: burst 30, 30 a minute     registered: burst 40, 60 a minute
//   creating writes    guest: burst 5,  5 a minute      registered: burst 10, 10 a minute
//
// The model below uses smaller buckets and slower refills than the API, so it waits before the
// API would refuse. A 429 is always reported as the test going too fast (or the daily question
// limit), never as a website fault.
import { writeFileSync } from "node:fs";
import type { Page, Request, Response, TestInfo } from "@playwright/test";
import { expect } from "@playwright/test";
import { apiUrl } from "./env";

type Kind = "guest" | "registered";

class Bucket {
  private tokens: number;
  private at = Date.now();
  constructor(
    private readonly capacity: number,
    private readonly perSecond: number,
  ) {
    this.tokens = capacity;
  }
  private refill(now = Date.now()): void {
    this.tokens = Math.min(this.capacity, this.tokens + ((now - this.at) / 1000) * this.perSecond);
    this.at = now;
  }
  take(): void {
    this.refill();
    this.tokens -= 1;
  }
  /** Milliseconds until at least `needed` tokens are free. */
  waitFor(needed: number): number {
    this.refill();
    const missing = Math.min(needed, this.capacity) - this.tokens;
    return missing <= 0 ? 0 : Math.ceil((missing / this.perSecond) * 1000);
  }
}

// API values with a margin: 80 % of the burst and of the refill rate.
const MODEL: Record<Kind, { all: [number, number]; writes: [number, number] }> = {
  guest: { all: [24, 0.4], writes: [4, (5 / 60) * 0.8] },
  registered: { all: [32, 0.8], writes: [8, (10 / 60) * 0.8] },
};

/** A page or tab load makes about 5 to 10 requests; keep room for that. */
const STEP_HEADROOM = 12;

type StepCount = { step: string; reads: number; writes: number; waitedMs: number };

export class ApiPacer {
  private readonly all: Bucket;
  private readonly writes: Bucket;
  private readonly base: string;
  private readonly steps: StepCount[] = [];
  private current: StepCount = { step: "start", reads: 0, writes: 0, waitedMs: 0 };
  readonly tooFast: string[] = [];

  constructor(
    private readonly page: Page,
    kind: Kind,
  ) {
    const m = MODEL[kind];
    this.all = new Bucket(...m.all);
    this.writes = new Bucket(...m.writes);
    this.base = `${apiUrl()}/api/`;
    this.steps.push(this.current);
    page.on("request", (r) => this.onRequest(r));
    page.on("response", (r) => this.onResponse(r));
  }

  private onRequest(request: Request): void {
    if (!request.url().startsWith(this.base) || request.method() === "OPTIONS") return;
    this.all.take();
    if (isLimitedWrite(request.method(), new URL(request.url()).pathname)) {
      this.writes.take();
      this.current.writes += 1;
    } else {
      this.current.reads += 1;
    }
  }

  private onResponse(response: Response): void {
    if (!response.url().startsWith(this.base) || response.status() !== 429) return;
    const where = routePattern(new URL(response.url()).pathname);
    const retry = Number(response.headers()["retry-after"] ?? "0");
    const daily = /\/messages(?:\/stream)?$/.test(where) && retry > 300;
    this.tooFast.push(
      daily
        ? `daily question limit reached (429 on ${response.request().method()} ${where}, Retry-After ${retry} s)`
        : `test went too fast (429 rate_limited on ${response.request().method()} ${where}, Retry-After ${retry} s)`,
    );
  }

  /** Call before each page or tab: waits until the next load fits in the modelled bucket. */
  async step(name: string): Promise<void> {
    this.current = { step: name, reads: 0, writes: 0, waitedMs: 0 };
    this.steps.push(this.current);
    const wait = this.all.waitFor(STEP_HEADROOM);
    if (wait > 0) {
      this.current.waitedMs += wait;
      await this.page.waitForTimeout(wait);
    }
  }

  /** Call before an action that creates rows (a conversation, a question, an insight). */
  async beforeWrite(): Promise<void> {
    const wait = Math.max(this.writes.waitFor(1), this.all.waitFor(STEP_HEADROOM));
    if (wait > 0) {
      this.current.waitedMs += wait;
      await this.page.waitForTimeout(wait);
    }
  }

  /** Attaches the counts and fails softly on any 429, labelled as a test problem. */
  async finish(testInfo: TestInfo): Promise<void> {
    const totals = this.steps.reduce(
      (t, s) => ({ reads: t.reads + s.reads, writes: t.writes + s.writes, waitedMs: t.waitedMs + s.waitedMs }),
      { reads: 0, writes: 0, waitedMs: 0 },
    );
    // Written to a file and attached by path: the JSON reporter would store a body as base64,
    // which the scan cannot read.
    const file = testInfo.outputPath("api-requests.json");
    writeFileSync(file, `${JSON.stringify({ totals, steps: this.steps, tooFast: this.tooFast }, null, 2)}\n`, {
      encoding: "utf-8",
    });
    await testInfo.attach("api-requests.json", { path: file, contentType: "application/json" });
    testInfo.annotations.push({
      type: "api requests",
      description: `${totals.reads + totals.writes} (${totals.writes} limited writes), paced ${Math.round(totals.waitedMs / 1000)} s`,
    });
    for (const message of this.tooFast) testInfo.annotations.push({ type: "not a website fault", description: message });
    expect.soft(this.tooFast, "429 from the API: the test went too fast, not a website fault").toEqual([]);
  }
}

/** The routes guarded by limit_writes in app/api (they create rows). */
export function isLimitedWrite(method: string, pathname: string): boolean {
  const p = pathname.replace(/^.*?(\/api\/)/, "$1");
  if (method === "POST" && (p === "/api/conversations" || p === "/api/insights")) return true;
  if (method === "POST" && /^\/api\/datasets\/[^/]+\/analyze$/.test(p)) return true;
  if (method === "PUT" && /^\/api\/runs\/[^/]+\/feedback$/.test(p)) return true;
  return false;
}

/** A path with ids replaced, safe to print. */
export function routePattern(pathname: string): string {
  return pathname.replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi, ":id");
}
