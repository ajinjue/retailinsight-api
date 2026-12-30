// npm run scan: makes the suite's output safe to keep or upload (the repository is public).
//   1. deletes forbidden files: traces and other archives, videos, error-context files and any
//      HTML report (its data is compressed, so it cannot be checked);
//   2. redacts tokens, user IDs, emails and the E2E account's email and password in every text
//      file;
//   3. checks again; if anything sensitive is left, deletes all output and exits 1.
// It prints only file names and the kind of match, never the matched text.
// Usage: node scan-artifacts.mjs [dir-or-file ...]   (default: test-results results.json playwright-report)
import { existsSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { redact, findLeaks } = require("./support/redact.cjs");

const here = path.dirname(fileURLToPath(import.meta.url));
const targets = (process.argv.length > 2 ? process.argv.slice(2) : ["test-results", "results.json", "playwright-report"]).map(
  (t) => path.resolve(here, t),
);

const FORBIDDEN = [/\.zip$/i, /^trace/i, /\.webm$/i, /\.har$/i, /^error-context/i, /\.network$/i];
const IMAGES = /\.(png|jpe?g)$/i;
const TEXT = /\.(json|md|txt|log|csv|html?|xml|ya?ml|js|css)$/i;

function walk(p, out = []) {
  if (!existsSync(p)) return out;
  if (statSync(p).isDirectory()) for (const name of readdirSync(p)) walk(path.join(p, name), out);
  else out.push(p);
  return out;
}

const rel = (p) => path.relative(here, p).split(path.sep).join("/");
let deleted = 0;
let redacted = 0;

// The HTML report packs its data into a compressed blob: it cannot be checked, so it is removed.
const report = path.resolve(here, "playwright-report");
if (targets.includes(report) && existsSync(report)) {
  rmSync(report, { recursive: true, force: true });
  console.log("deleted playwright-report/ (HTML reports cannot be checked)");
}

for (const file of targets.flatMap((t) => walk(t))) {
  const base = path.basename(file);
  if (FORBIDDEN.some((re) => re.test(base))) {
    rmSync(file, { force: true });
    deleted += 1;
    continue;
  }
  if (IMAGES.test(base)) continue;
  if (!TEXT.test(base)) {
    // Unknown binary content cannot be checked reliably.
    rmSync(file, { force: true });
    deleted += 1;
    continue;
  }
  const before = readFileSync(file, "utf-8");
  const after = redact(before);
  if (after !== before) {
    writeFileSync(file, after, { encoding: "utf-8" });
    redacted += 1;
  }
}

const leaks = [];
for (const file of targets.flatMap((t) => walk(t))) {
  const base = path.basename(file);
  const binary = IMAGES.test(base);
  const kinds = findLeaks(readFileSync(file, binary ? "latin1" : "utf-8"), binary);
  if (FORBIDDEN.some((re) => re.test(base))) kinds.push("forbidden file");
  if (kinds.length) leaks.push(`${rel(file)}: ${kinds.join(", ")}`);
}

if (leaks.length) {
  for (const line of leaks) console.log(`still sensitive after redaction: ${line}`);
  for (const t of targets) rmSync(t, { recursive: true, force: true });
  console.log("All test output was deleted. Nothing may be uploaded.");
  process.exit(1);
}
console.log(`scan passed: ${deleted} file(s) deleted, ${redacted} file(s) redacted, nothing sensitive left.`);
