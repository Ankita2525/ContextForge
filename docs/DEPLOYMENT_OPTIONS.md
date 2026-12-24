# Hosting options for the public showcase (research, not deployment)

Checked **2026-12-23** against the providers' own documentation pages (fetched and read that day; URLs below). Nothing was created, no account was opened, no payment detail was entered, no service was contacted except to read public documentation. Provider terms change: **every figure here must be re-read on the day of any real deployment.** No uptime is promised for any option.

## Recommendation

1. **Primary public experience: the static Snapshot-search site** (`web/showcase`, built by `scripts/phase7_bundle.py`) on a free static host. It needs no server, database, model or paid API; it was verified to search with no backend reachable (see the Phase 7 report). **GitHub Pages is the first choice**; Cloudflare is the alternative.
2. **A live hosted backend is not established as feasible at zero cost and is not recommended.** The only free OpenSearch offer found cannot satisfy the project's isolation requirements, and the chain of free tiers has three independent idle-suspension behaviours. The architecture is documented below so the decision can be revisited, but no deployment configuration for it is shipped, because shipping one would imply it works.
3. Keep the full verified stack (PostgreSQL authority, OpenSearch candidate index, Context API, sandbox, distributed experiments) as the **local** reproducible product, documented in the README.

## Static hosting

| | GitHub Pages | Cloudflare Pages |
|---|---|---|
| Cost | $0 on GitHub Free, **public repositories only** | $0 on the Free plan |
| Account needed | GitHub account (already used) | new Cloudflare account |
| Size / count | published site ≤ **1 GB**; recommended source repo ≤ 1 GB | ≤ **20,000 files** per site, ≤ **25 MiB** per file |
| Traffic | **soft** limit 100 GB/month; may be rate-limited (HTTP 429) | no bandwidth figure on the limits page I read |
| Builds | soft 10/hour, not applicable to a custom Actions workflow; deploy times out after 10 min | 500 builds/month on Free; or Direct Upload (no build) |
| Terms to respect | not for commercial transactions or SaaS; "primarily a showcase for personal and organizational projects"; no sensitive transactions | Cloudflare terms (not reviewed in depth) |
| This site's footprint | 2.4 MB, 11 files (≈ 605 KB on the wire for a first visit) | same |

* GitHub Pages: <https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits> and <https://docs.github.com/en/site-policy/github-terms/github-terms-for-additional-products-and-features> (the Pages section). The limits page states Pages is "available in public repositories with GitHub Free"; a **private** repository would need a paid plan, so Pages on the free plan means the repository that Pages serves from is public. That is why the runbook recommends a *dedicated publication repository* containing only the showcase source, the approved data and the notices.
* Cloudflare Pages: <https://developers.cloudflare.com/pages/platform/limits/>. Cloudflare's getting-started page (updated 2026-11-30) now steers *new* static sites to Workers static assets; I did **not** verify Workers' free static-asset limits, so treat Cloudflare as a secondary option needing a fresh review.
* Render static sites are also free (<https://render.com/docs/free>) but count against Render's monthly bandwidth/pipeline allowance; not evaluated further.

Both static options serve **files only**: no per-request logging is added by this project, the page makes no third-party requests (verified in a real browser), and the content-security policy is delivered as a `<meta>` tag because these hosts do not let a project set headers. Not verified: any host-side access logs the provider keeps.

## Live backend: what was investigated

Architecture asked about: **Render** free web service (API) + **Neon** free PostgreSQL (authority) + **Aiven** free OpenSearch (candidate index), using the documentation-only public profile.

| Component | Official statements (2026-12-23) | Consequence for this project |
|---|---|---|
| Render free web service <https://render.com/docs/free>, <https://render.com/pricing> | 512 MB RAM, < 1 CPU; **spins down after 15 min without inbound traffic**, ~1 min to start (loading page shown); 750 free instance-hours per workspace per month, **all free services suspended** when used up; ephemeral filesystem; may restart at any time; may suspend services that generate unusually high outbound traffic; single instance only | cold start of about a minute for the first visitor after idle; the API alone measured 200–300 MB resident here (below), so the 512 MB budget is tight and was **not** verified on Linux |
| Render free PostgreSQL (same page) | 1 GB; **expires 30 days after creation** (14-day grace, then deleted); no backups | not usable as a durable authority; Neon considered instead |
| Neon free PostgreSQL <https://neon.com/docs/introduction/plans>, <https://neon.com/faqs/free-plan-limits-and-quotas> (updated 2026-12-07) | 100 CU-hours/project/month, 1 GB storage, 5 GB egress; **scale to zero after 5 min, cannot be disabled**; compute suspended when a quota is exhausted (no overage billing); 6 h restore history | storage is ample (the authority is a few MB). Every first request after 5 idle minutes must wake the database; the verified API **fails closed (HTTP 503)** while the authority is unreachable, so a wake-up shows as an error or a delay. Wake latency was **not** measured |
| Aiven free OpenSearch <https://aiven.io/docs/products/opensearch/concepts/opensearch-free-tier>, <https://aiven.io/docs/products/opensearch/howto/create-free-tier-opensearch> | 4 GB RAM, 20 GB, 2 shards; 50 concurrent connections; one free service per organization; cloud provider/region **fixed by Aiven, not selectable**; no SLA; **idle shutdown** and first-use shutdown (service powers off, restart from the console); **"No security plugin"**; created only through the console; Aiven may change configuration | see below |

### Why the live stack is not recommended

1. **Isolation requirements cannot be demonstrated on the free OpenSearch.** The public profile requires a separate serving index, physical index/shard verification, cluster-identity checks and a read-only search principal distinct from the ingestion principal. Aiven's own page lists "No security plugin" for the free tier, and I could not verify (without creating an account) what authentication and roles a free service offers. The project rule is: *if the provider cannot support the safeguards, do not weaken them.* Least-privilege separation is therefore **not established**.
2. **Not always-on.** Three independent suspension mechanisms are in the request path (Render 15 min, Neon 5 min, Aiven idle shutdown that needs a person to restart from a console). A recruiter-facing link would intermittently be slow or down, and recovering one component needs owner action. Keep-alive pings are excluded by the task rules (and would conflict with providers' fair-use language).
3. **OpenSearch does not fit a free application host.** The single-node OpenSearch container in the Phase 6 experiment used **870 MiB of its 1 GiB limit** (measured), well above Render's 512 MB; so a hosted index must be the external, idle-shutdown service above.
4. **Region and availability for a new account were not verified** (the owner's account-creation region cannot be tested without creating an account).
5. **Cold start of the API itself is cheap, the dependencies are not.** Measured locally, the API became ready in **1.5 s** and the first request after start took 151 ms (BM25) — but that measurement had warm, local dependencies.

### Measured footprint of the real API (this Mac, public profile, single node)

`ops/measurements/phase7/runtime-footprint.json` (script: `scripts/phase7_runtime_footprint.py`): one uvicorn worker. Resident memory of the API process tree: 301 MB right after readiness, 257 MB after 60 BM25 queries, 206 MB after 150 hybrid queries, 205 MB after 300 (macOS accounting; the number fell as the OS compressed pages). Embedding model file: 133 MB (`model.onnx`) + 0.7 MB tokenizer. Cold start to `/readyz` = 1.5 s; first vector request 205 ms. **Not** measured: Linux resident size, a hard 512 MB cap (macOS cannot cap a process), behaviour while PostgreSQL is waking, network latency to external services.

### If the owner still wants a live demo later

Prerequisites that would have to be *established* first (each is a task, none was done):

* a free OpenSearch offering with authentication/roles that support separate ingestion and read-only principals, TLS verified by the client, and a stable cluster identity to pin;
* an always-on or acceptably-waking authority database, measured wake latency, and a decision on how the UI should present waking (never silently substituting the snapshot on an authority failure);
* a rate limit, request-size/time bounds and origin policy at the edge (the API already bounds payload, response, time and concurrency, and fails closed);
* an outside-network validation plan: from a different network, open the exact URL, run new queries, check sources/ranking/freshness labels, test mobile, test after the provider's inactivity period, and record what failed.

Until then the live mode, if ever added, must be labelled separately from Snapshot search, and any fallback to the snapshot must be opt-in and visibly labelled; the snapshot is never substituted on an authority failure.

## What would update automatically, and what would not

Nothing updates automatically. The static site is a fixed, versioned snapshot; changing it needs the owner-run refresh procedure in `docs/SNAPSHOT_REFRESH.md` and a new approval. Nothing is fetched from upstream per query.
