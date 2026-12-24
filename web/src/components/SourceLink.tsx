import { safeHref } from "@/lib/safe";
import { ExternalIcon } from "./Icons";

/** A citation link. Only HTTPS URLs on the allowlisted host become anchors; synthetic `.invalid`
 * sandbox URLs are shown as non-navigable labels; anything else is shown as inert text. */
export function SourceLink({ url, label = "Open source" }: { url: string; label?: string }) {
  const h = safeHref(url);
  if (h.kind === "link") {
    return (
      <a className="link-ext" href={h.href} target="_blank" rel="noopener noreferrer nofollow">
        {label} <ExternalIcon />
        <span className="sr-only"> (opens {h.host} in a new tab)</span>
      </a>
    );
  }
  if (h.kind === "synthetic") {
    return <span className="nolink">Synthetic source label (not a real link): {h.label}</span>;
  }
  return <span className="nolink">Source link withheld (not an allowlisted HTTPS URL)</span>;
}
