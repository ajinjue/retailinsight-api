// A request address that is safe to print in a public log: origin and path, with ids, numbers
// and long segments replaced, every query value removed (only the keys stay), no fragment, and
// the result passed through redact() as well.
import { redact } from "./redact.cjs";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function safeAddress(raw: string): string {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return "[unreadable address]";
  }
  if (url.protocol === "data:" || url.protocol === "blob:") return `${url.protocol}[contents removed]`;
  const path = url.pathname
    .split("/")
    .map((segment) => {
      if (UUID.test(segment)) return ":id";
      if (/^\d+$/.test(segment)) return ":n";
      if (segment.length > 40) return ":long";
      return segment;
    })
    .join("/");
  const keys = [...new Set(url.searchParams.keys())].map((k) => (k.length > 40 ? ":long" : k));
  const query = keys.length ? `?${keys.map((k) => `${k}=*`).join("&")}` : "";
  return redact(`${url.origin}${path}${query}`);
}
