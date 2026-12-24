import { parseSnippet } from "@/lib/safe";

/** Renders the API's escaped snippet fragment as text nodes plus <mark> only. */
export function Snippet({ html, className = "snippet" }: { html: string; className?: string }) {
  const segs = parseSnippet(html);
  return (
    <p className={className}>
      {segs.map((s, i) => (s.mark ? <mark key={i}>{s.text}</mark> : <span key={i}>{s.text}</span>))}
    </p>
  );
}
