"use strict";
// One redaction rule for everything this suite prints or writes (the repository is public, so
// CI logs and uploaded files can be read by anyone). Used by the console reporter, the findings
// files, the screenshot masks and scan-artifacts.mjs.
//
// Plain CommonJS so the TypeScript tests and the Node scan script share the same code.

const MARK = "[redacted";

/** Patterns that are safe to look for in any text. [kind, regex] */
const TEXT_PATTERNS = [
  ["jwt", /eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}/g],
  ["bearer", /Bearer\s+[A-Za-z0-9._~+/=-]{8,}/gi],
  [
    "token-field",
    /((?:access_token|refresh_token|provider_token|provider_refresh_token)(?:\\?"|%22)?\s*(?::|=|%3A|%3D)\s*(?:\\?"|%22)?)(?!\[redacted)(?!%22)[^"&\s,}\\%]{6,}/gi,
  ],
  ["uuid", /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi],
  ["email", /[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+/g],
];

/**
 * Patterns that are also meaningful inside binary files (screenshots). Short generic patterns
 * such as an email shape match random bytes, so binary files are checked only for these.
 */
const BINARY_KINDS = new Set(["jwt", "bearer"]);

/** The forms in which an environment secret could appear in a file. */
function secretForms() {
  const forms = [];
  for (const name of ["E2E_EMAIL", "E2E_PASSWORD"]) {
    const value = process.env[name];
    if (!value || value.length < 4) continue;
    const variants = new Set([
      value,
      JSON.stringify(value).slice(1, -1),
      encodeURIComponent(value),
      value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"),
    ]);
    for (const v of variants) forms.push([name === "E2E_EMAIL" ? "account-email" : "account-password", v]);
  }
  return forms;
}

/** Returns the text with every token, id, email and account secret replaced. */
function redact(text) {
  let out = String(text);
  for (const [kind, value] of secretForms()) out = out.split(value).join(`${MARK}:${kind}]`);
  for (const [kind, re] of TEXT_PATTERNS) {
    out = kind === "token-field" ? out.replace(re, `$1${MARK}]`) : out.replace(re, `${MARK}:${kind}]`);
  }
  return out;
}

/**
 * The kinds of sensitive content still present (never the content itself).
 * binary=true checks only the patterns that cannot match random bytes by chance.
 */
function findLeaks(text, binary = false) {
  const found = new Set();
  const s = String(text);
  for (const [kind, value] of secretForms()) if (s.includes(value)) found.add(kind);
  for (const [kind, re] of TEXT_PATTERNS) {
    if (binary && !BINARY_KINDS.has(kind)) continue;
    re.lastIndex = 0;
    if (re.test(s)) found.add(kind);
    re.lastIndex = 0;
  }
  return [...found];
}

/** Source strings for page-side masking (screenshots): uuid, email and jwt shapes. */
const MASK_SOURCES = TEXT_PATTERNS.filter(([k]) => k === "uuid" || k === "email" || k === "jwt").map(
  ([, re]) => re.source,
);

module.exports = { redact, findLeaks, MASK_SOURCES };
