// The registered journey deletes only what this run created, identified by the ids captured
// from its own create responses. Nothing is looked up by name or deleted by pattern: if an
// upload may have happened without a captured id, nothing is deleted and the test fails with the
// unique file name so the owner can remove it by hand.
import type { Page } from "@playwright/test";
import { apiUrl } from "./env";

type Item = { kind: "dataset" | "insight"; id: string; deleted: boolean };

export class CreatedByThisRun {
  private readonly items: Item[] = [];
  uploadStarted = false;

  constructor(readonly tag: string) {}

  add(kind: Item["kind"], id: string): void {
    if (!/^[0-9a-f-]{36}$/i.test(id)) throw new Error(`Unexpected ${kind} id shape.`);
    if (!this.items.some((i) => i.kind === kind && i.id === id)) this.items.push({ kind, id, deleted: false });
  }

  markDeleted(kind: Item["kind"], id: string): void {
    for (const i of this.items) if (i.kind === kind && i.id === id) i.deleted = true;
  }

  has(kind: Item["kind"]): boolean {
    return this.items.some((i) => i.kind === kind);
  }

  pending(): Item[] {
    // Insights first: deleting the dataset removes its insights anyway, but an explicit delete
    // keeps the result clear when the dataset delete fails.
    return this.items.filter((i) => !i.deleted).sort((a, b) => (a.kind === b.kind ? 0 : a.kind === "insight" ? -1 : 1));
  }

  /**
   * Deletes every pending item through the API from inside the signed-in page, so the session
   * token never leaves the browser. Returns problems (ids are not included).
   */
  async deletePending(page: Page): Promise<string[]> {
    const problems: string[] = [];
    for (const item of this.pending()) {
      const status = await deleteFromPage(page, `/api/${item.kind}s/${item.id}`);
      if (status === 204 || status === 404) item.deleted = true;
      else problems.push(`Cleanup could not delete a ${item.kind} from this run (status ${status}).`);
    }
    if (this.uploadStarted && !this.has("dataset")) {
      problems.push(
        `The upload of "${this.tag}.csv" may have created a dataset whose id was not captured. Nothing was deleted: check Data for "${this.tag}" and delete it by hand.`,
      );
    }
    return problems;
  }
}

/** Status of DELETE <api><path> sent by the page with its own session; negative = no session. */
export async function deleteFromPage(page: Page, apiPath: string): Promise<number> {
  return page.evaluate(
    async ({ base, apiPath }) => {
      const key = Object.keys(localStorage).find((k) => /^sb-.+-auth-token$/.test(k));
      if (!key) return -1;
      let token: unknown;
      try {
        token = JSON.parse(localStorage.getItem(key) ?? "{}").access_token;
      } catch {
        return -2;
      }
      if (typeof token !== "string" || !token) return -3;
      try {
        const r = await fetch(`${base}${apiPath}`, { method: "DELETE", headers: { Authorization: `Bearer ${token}` } });
        return r.status;
      } catch {
        return -4;
      }
    },
    { base: apiUrl(), apiPath },
  );
}
