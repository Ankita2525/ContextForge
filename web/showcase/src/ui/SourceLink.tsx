import { SOURCE_URL } from "../engine/artifact.ts";
import { ExternalIcon } from "../../../src/components/Icons";

/** A citation link. Only an exact pinned `https://github.com/<repo>/blob/<40-hex>/<path>` URL
 * becomes an anchor; anything else is inert text (the artifact validator already refuses it). */
export function SourceLink({ url, label = "Open source on GitHub" }: { url: string; label?: string }) {
  if (!SOURCE_URL.test(url)) return <span className="nolink">Source link withheld (not a pinned GitHub file URL)</span>;
  return (
    <a className="link-ext" href={url} target="_blank" rel="noopener noreferrer nofollow">
      {label} <ExternalIcon />
      <span className="sr-only"> (opens github.com in a new tab)</span>
    </a>
  );
}
