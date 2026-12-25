import { hashFor } from "../lib";
import { ArrowRightIcon } from "./icons";

/** Plain-language split between what runs in this public page and what only runs in the local full system. */
export function HomePaths() {
  return (
    <section className="paths" aria-labelledby="paths-h">
      <h2 id="paths-h" className="sr-only">What runs where</h2>
      <article className="path-col">
        <p className="eyebrow">This public demo</p>
        <h3>Search a fixed snapshot</h3>
        <ul>
          <li>Genuine FastAPI and OpenSearch documentation, pinned to exact upstream commits.</li>
          <li>Keyword ranking (BM25F) computed in your browser. Nothing you type leaves the page.</li>
          <li>Every result shows why it ranks where it does and links to the exact source file.</li>
        </ul>
        <p className="small">Semantic and hybrid ranking need a model and a service, so they run in the full local system, not in this snapshot.</p>
      </article>
      <article className="path-col">
        <p className="eyebrow">Full system · tested locally</p>
        <h3>Verified retrieval for people and AI</h3>
        <ul>
          <li>Keyword, semantic and hybrid ranking over PostgreSQL and OpenSearch.</li>
          <li>Each result re-checked against the source of truth for version and permissions before it is returned.</li>
          <li>A Context API that hands AI applications cited evidence within a token budget.</li>
        </ul>
        <p className="path-links">
          <a href={hashFor("architecture")}>How it works <ArrowRightIcon /></a>
          <a href={hashFor("workspace")}>Measured results <ArrowRightIcon /></a>
        </p>
      </article>
    </section>
  );
}
