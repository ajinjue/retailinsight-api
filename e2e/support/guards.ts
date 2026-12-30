// Guards that keep the suite safe to repeat:
// - every guest is a real Supabase account and anonymous sign-ins are limited to 10 per hour per IP,
//   so a test may sign in as a guest at most once (a second attempt is blocked before it leaves
//   the browser);
// - questions cost money, so starting a conversation or asking a question is blocked unless
//   RUN_AI_QUESTION=1, and even then at most once per test.
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { Page, Request, Route } from "@playwright/test";
import { apiUrl } from "./env";

type Options = {
  /** 1 for the guest journey, 0 for the registered one. */
  maxGuestSignIns: number;
  /** True only when RUN_AI_QUESTION=1 and this project may ask. */
  allowAi: boolean;
};

const SIGNUP = /\/auth\/v1\/signup(?:\?|$)/;

export class Guards {
  readonly violations: string[] = [];
  guestSignIns = 0;
  conversationsStarted = 0;
  questionsAsked = 0;

  constructor(private readonly opts: Options) {}

  async install(page: Page): Promise<void> {
    const api = new URL(apiUrl());
    const context = page.context();
    await context.route(SIGNUP, (route) => this.onSignup(route));
    // Matched by path on every host, so a different API address cannot slip past the guard.
    await context.route(
      (url) => normalise(url.pathname).includes("/api/conversations"),
      (route, request) => this.onApi(route, request, api),
    );
  }

  private async onSignup(route: Route): Promise<void> {
    if (route.request().method() !== "POST") return route.fallback();
    if (this.guestSignIns >= this.opts.maxGuestSignIns) {
      this.violations.push(
        this.opts.maxGuestSignIns === 0
          ? "A guest sign-in was attempted in the registered journey (blocked)."
          : "A second guest sign-in was attempted in one test (blocked: each run may create one guest per browser).",
      );
      return route.abort("blockedbyclient");
    }
    this.guestSignIns += 1;
    return route.fallback();
  }

  private async onApi(route: Route, request: Request, api: URL): Promise<void> {
    const url = new URL(request.url());
    const pathname = normalise(url.pathname);
    const apiBase = normalise(api.pathname);
    if (url.origin !== api.origin || !pathname.startsWith(`${apiBase}/api/`)) {
      // A question sent to any other address (a different API host) is blocked too; other
      // /api/ paths elsewhere (for example the website's own server functions) pass.
      if (request.method() === "POST" && pathname.includes("/api/conversations")) {
        this.violations.push("A POST to /api/conversations on an address other than API_URL was blocked.");
        return route.abort("blockedbyclient");
      }
      return route.fallback();
    }
    const rest = pathname.slice(apiBase.length);
    if (request.method() !== "POST" || !rest.startsWith("/api/conversations")) return route.fallback();

    const isStart = rest === "/api/conversations";
    const isQuestion = /^\/api\/conversations\/[^/]+\/messages(?:\/stream)?$/.test(rest);
    if (!isStart && !isQuestion) {
      // Block by default: any other POST under /api/conversations could start a paid path.
      this.violations.push("An unexpected POST under /api/conversations was blocked.");
      return route.abort("blockedbyclient");
    }
    if (!this.opts.allowAi) {
      this.violations.push(
        isStart
          ? "The page tried to start a conversation without RUN_AI_QUESTION=1 (blocked: no empty conversation was created)."
          : "The page tried to ask a question without RUN_AI_QUESTION=1 (blocked: nothing was spent).",
      );
      return route.abort("blockedbyclient");
    }
    if (isStart) {
      if (this.conversationsStarted >= 1) {
        this.violations.push("A second conversation was started in one test (blocked).");
        return route.abort("blockedbyclient");
      }
      this.conversationsStarted += 1;
    } else {
      if (this.questionsAsked >= 1) {
        this.violations.push("A second question was asked in one test (blocked).");
        return route.abort("blockedbyclient");
      }
      this.questionsAsked += 1;
    }
    return route.fallback();
  }
}

/** Collapses repeated slashes and drops a trailing one ("//api/x/" -> "/api/x"). */
export function normalise(pathname: string): string {
  return pathname.replace(/\/{2,}/g, "/").replace(/\/+$/, "");
}

// --- Local guest ledger (not used in CI, where every run has a fresh machine and address) ---

const LEDGER = path.resolve(__dirname, "..", ".guest-ledger.json");
const WINDOW_MS = 60 * 60 * 1000;
/** Supabase allows 10 per hour per IP; keep 2 for the owner's own manual checks. */
const LOCAL_LIMIT = 8;

/** Records a guest sign-in before it happens, or refuses when the hourly budget is used up. */
export function reserveLocalGuestSignIn(now = Date.now()): void {
  let times: number[] = [];
  try {
    const parsed: unknown = JSON.parse(readFileSync(LEDGER, "utf-8"));
    if (Array.isArray(parsed)) times = parsed.filter((t): t is number => typeof t === "number");
  } catch {
    times = [];
  }
  const recent = times.filter((t) => now - t < WINDOW_MS);
  if (recent.length >= LOCAL_LIMIT) {
    const waitMin = Math.ceil((WINDOW_MS - (now - Math.min(...recent))) / 60000);
    throw new Error(
      `This PC created ${recent.length} guest accounts in the last hour (limit ${LOCAL_LIMIT} of Supabase's 10). Wait about ${waitMin} minutes.`,
    );
  }
  recent.push(now);
  writeFileSync(LEDGER, `${JSON.stringify(recent)}\n`, { encoding: "utf-8" });
}
