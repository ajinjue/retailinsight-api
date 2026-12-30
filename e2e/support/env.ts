// Settings read from the environment. Nothing here is ever printed.

/** Accepts only plain https origins (no credentials, query or fragment). */
export function httpsOrigin(name: string, value: string | undefined): string {
  if (!value) throw new Error(`${name} is not set.`);
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`${name} is not a valid URL.`);
  }
  if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash) {
    throw new Error(`${name} must be a plain https:// address.`);
  }
  return url.origin + url.pathname.replace(/\/+$/, "");
}

export const DEFAULT_API_URL = "https://retailinsight-api.onrender.com";

export function apiUrl(): string {
  return httpsOrigin("API_URL", process.env.API_URL || DEFAULT_API_URL);
}

export function demoUrl(): string {
  return httpsOrigin("DEMO_URL", process.env.DEMO_URL);
}

/** Questions cost money: only with RUN_AI_QUESTION=1. */
export const RUN_AI = process.env.RUN_AI_QUESTION === "1";

/** The one guest project that may ask a question when RUN_AI_QUESTION=1. */
export const GUEST_AI_PROJECT = "chromium";

export const IN_CI = Boolean(process.env.CI);

export function hasCredentials(): boolean {
  return Boolean(process.env.E2E_EMAIL) && Boolean(process.env.E2E_PASSWORD);
}
