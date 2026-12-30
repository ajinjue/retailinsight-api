import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";

/** A unique name for everything one run creates, e.g. e2e-202612291530-a1b2c3. */
export function runTag(now = new Date()): string {
  const stamp = now.toISOString().replace(/[-:T]/g, "").slice(0, 12);
  return `e2e-${stamp}-${randomBytes(3).toString("hex")}`;
}

/**
 * A small messy file built in memory from the repository's sample: the header and the first 300
 * rows of sample-data/demo_retail_messy.csv. Those rows hold 27 sales amounts written as text
 * ("$112.99"), 10 duplicate rows, category spelling variants and mixed date formats, so the
 * Columns tab shows "needs cleaning" and Clean has work to do. The dataset is named after the file.
 */
export function smallMessyCsv(tag: string): { name: string; mimeType: string; buffer: Buffer } {
  const source = path.resolve(__dirname, "..", "..", "sample-data", "demo_retail_messy.csv");
  const lines = readFileSync(source, "utf-8").split(/\r?\n/).slice(0, 301);
  return { name: `${tag}.csv`, mimeType: "text/csv", buffer: Buffer.from(`${lines.join("\n")}\n`, "utf-8") };
}
