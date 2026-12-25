import { useEffect, useState } from "react";
import { useEngine } from "../engine-context";
import { formatUtc, repoLabel } from "../lib";

export function NoticesPage() {
  const { engine, info } = useEngine();
  const [text, setText] = useState<string | null>(null);
  useEffect(() => { engine.notices().then(setText).catch(() => setText("")); }, [engine]);
  return (
    <>
      <header className="page-intro" aria-labelledby="notices-title"><h1 id="notices-title">Notices and attribution</h1>
        <p className="page-lede">All documentation excerpts belong to their upstream projects and are reproduced under their open-source licences, as modified excerpts. Each result links to the exact upstream file at the pinned commit.</p>
        <p className="small">To ask for an excerpt to be removed, contact the site owner through the repository that publishes this site; removals take effect in the next snapshot version.</p></header>
      {info.manifest.sources.map((s) => (
        <section key={s.repo} className="source-card" aria-label={repoLabel(s.repo)}>
          <h2>{s.site_name} <span className="badge ok">{s.license_spdx}</span></h2>
          <p>{s.attribution}</p>
          <table className="kv"><tbody>
            <tr><th scope="row">Repository</th><td><a href={s.repo_url} target="_blank" rel="noopener noreferrer nofollow">{s.repo}</a></td></tr>
            <tr><th scope="row">Pinned commit</th><td className="numeric">{s.commit}</td></tr>
            <tr><th scope="row">Snapshot commit time</th><td>{formatUtc(s.commit_time)}</td></tr>
            <tr><th scope="row">Fetched by this project</th><td>{formatUtc(s.fetched_at)}</td></tr>
            <tr><th scope="row">Licence text</th><td><a href={s.license_url} target="_blank" rel="noopener noreferrer nofollow">upstream licence file at the pinned commit</a></td></tr>
          </tbody></table>
        </section>
      ))}
      <section className="panel" aria-labelledby="notice-h">
        <h2 id="notice-h">Full notice text</h2>
        <p className="small">This file ships with the snapshot (integrity-checked like the data) and includes the complete licence texts, the statement of changes, and the trademark notice.</p>
        {text === null ? <div className="skeleton" /> : <pre className="code notice-text" tabIndex={0} aria-label="Notice file contents">{text}</pre>}
      </section>
    </>
  );
}
