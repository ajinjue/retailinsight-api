// The only console reporter: CI job logs are public and cannot be cleaned afterwards, so every
// line is redacted (tokens, user IDs, emails, the account's own email and password) before it is
// printed. Page text is never printed; errors are shortened.
import type { FullConfig, FullResult, Reporter, Suite, TestCase, TestResult } from "@playwright/test/reporter";
import { redact } from "../support/redact.cjs";

const ANSI = /\u001b\[[0-9;]*m/g;
const MAX_ERROR = 1500;

function clean(text: string | undefined): string {
  return redact((text ?? "").replace(ANSI, "")).trim();
}

export default class SafeReporter implements Reporter {
  private passed = 0;
  private failed = 0;
  private skipped = 0;

  printsToStdio(): boolean {
    return true;
  }

  onBegin(_config: FullConfig, suite: Suite): void {
    console.log(`Running ${suite.allTests().length} test(s), one at a time.`);
  }

  onTestEnd(test: TestCase, result: TestResult): void {
    const project = test.parent.project()?.name ?? "?";
    const seconds = Math.round(result.duration / 1000);
    if (result.status === "skipped") this.skipped += 1;
    else if (result.status === test.expectedStatus) this.passed += 1;
    else this.failed += 1;
    console.log(`[${project}] ${clean(test.title)}: ${result.status} (${seconds} s)`);
    for (const a of result.annotations ?? test.annotations) {
      if (a.type === "skip") console.log(`    skipped: ${clean(a.description)}`);
      else if (a.description) console.log(`    ${clean(a.type)}: ${clean(a.description)}`);
    }
    for (const error of result.errors) {
      const text = clean(error.message);
      console.log(`    error: ${text.length > MAX_ERROR ? `${text.slice(0, MAX_ERROR)} …` : text}`);
    }
  }

  onStdOut(chunk: string | Buffer): void {
    process.stdout.write(`${clean(chunk.toString())}\n`);
  }

  onStdErr(chunk: string | Buffer): void {
    process.stderr.write(`${clean(chunk.toString())}\n`);
  }

  onError(error: { message?: string }): void {
    console.log(`error: ${clean(error.message)}`);
  }

  onEnd(result: FullResult): void {
    console.log(`Finished: ${result.status}. ${this.passed} passed, ${this.failed} failed, ${this.skipped} skipped.`);
  }
}
