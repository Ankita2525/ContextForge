/** Safe handling of untrusted strings. Nothing from the API or from source documents is ever
 * rendered as HTML: snippets are tokenised into text and `<mark>` segments and rendered as React
 * text nodes; links are only produced for HTTPS URLs on an explicit host allowlist. */

export type Segment = { text: string; mark: boolean };

const ENTITIES: Record<string, string> = {
  "&amp;": "&",
  "&lt;": "<",
  "&gt;": ">",
  "&quot;": '"',
  "&#x27;": "'",
  "&#39;": "'",
};

export function decodeEntities(s: string): string {
  return s.replace(/&(?:amp|lt|gt|quot|#x27|#39);/g, (m) => ENTITIES[m] ?? m);
}

/** Parse the backend's snippet fragment: text with HTML-escaped characters and `<mark>…</mark>`
 * as the ONLY markup. Any other angle bracket is treated as plain text, never as an element. */
export function parseSnippet(html: string): Segment[] {
  const out: Segment[] = [];
  let mark = false;
  let last = 0;
  const re = /<(\/?)mark>/g;
  const push = (raw: string, m: boolean) => {
    if (raw) out.push({ text: decodeEntities(raw), mark: m });
  };
  for (let m = re.exec(html); m; m = re.exec(html)) {
    push(html.slice(last, m.index), mark);
    mark = m[1] !== "/";
    last = m.index + m[0].length;
  }
  push(html.slice(last), mark);
  return out;
}

/** Hosts a result link may point to (genuine upstream sources only). */
export const LINK_HOSTS: ReadonlySet<string> = new Set(["github.com"]);

export type Href =
  | { kind: "link"; href: string; host: string }
  | { kind: "synthetic"; label: string }
  | { kind: "blocked" };

export function safeHref(raw: string): Href {
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    return { kind: "blocked" };
  }
  if (u.protocol !== "https:" || u.username || u.password) return { kind: "blocked" };
  const host = u.hostname.toLowerCase();
  if (host === "invalid" || host.endsWith(".invalid")) {
    return { kind: "synthetic", label: `${host}${u.pathname}` };
  }
  if (!LINK_HOSTS.has(host) || (u.port && u.port !== "443")) return { kind: "blocked" };
  return { kind: "link", href: u.toString(), host };
}
