// Checks the addresses and wakes the API (Render's free plan sleeps; the first request can take
// about a minute). Free: GET /health needs no account.
import { apiUrl, demoUrl, hasCredentials, IN_CI } from "./support/env";

export default async function globalSetup(): Promise<void> {
  demoUrl();
  const api = apiUrl();
  if (IN_CI && (process.env.E2E_EMAIL || process.env.E2E_PASSWORD)) {
    throw new Error("The registered journey never runs in CI.");
  }
  if (hasCredentials()) console.log("Registered journey enabled (credentials are set; they are never printed).");

  const deadline = Date.now() + 120_000;
  let last = "no response";
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${api}/health`, { signal: AbortSignal.timeout(30_000) });
      if (r.ok) return;
      last = `status ${r.status}`;
    } catch (e) {
      last = e instanceof Error ? e.name : "error";
    }
    await new Promise((resolve) => setTimeout(resolve, 5_000));
  }
  throw new Error(`The API did not wake up within 120 s (${last}).`);
}
