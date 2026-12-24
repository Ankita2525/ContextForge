# ContextForge | Product and technical specification

## Goal

Build a reusable enterprise context and search service that answers three engineering questions:

1. How can diverse information sources be normalized and indexed incrementally?
2. How can keyword and semantic search be evaluated and improved with rank fusion, reranking and explicit relevance evidence?
3. How can an AI application retrieve current, authorized source evidence without relying solely on a potentially stale index?

The main deliverable is a working service, source inspection and search interface, developer context API, and reproducible experiments. The project is a controlled demonstration, not an enterprise deployment or a claim of commercial product parity.

## User journeys

### Public corpus
A visitor searches actual public open-source issues, documentation and releases. Results contain a source URL, source update timestamp (when available), indexing timestamp, source type, snippet and ranking details. A sync status panel explains when the corpus was last refreshed and any source failures. If data is stale or missing, report that honestly. Scopes and content reuse must comply with source terms and licenses; retain only needed excerpts/metadata, never publish unnecessary personal information.

Start with a small allowlisted selection of well-maintained open-source projects. GitHub's public API is a practical source for issues and release records. Fetch documentation via permitted public repositories or feeds. Do not use private repo credentials, scrape authenticated sites or imply affiliation. Honor rate limits and conditional requests; sync incrementally with checkpoints. Live ingestion is opt-in in development, deterministic fixtures are used by tests.

### Enterprise sandbox
A visitor can use clearly simulated tenant personas in isolated demo data. Search across example documents, tickets and messages, inspect the source/version provenance, and run a demonstration of updates, deletion, permission revocation and group membership changes. The sandbox uses clearly labeled synthetic records, separate authentication/scoping, and no real private enterprise data. A local source simulator serves as the authoritative source of document versions and permissions.

### Developer context API
Return structured, token-budgeted evidence containing relevant snippets, IDs, rank scores, source citations, version and freshness information. The API is scoped to an authenticated or explicitly public principal. Clients integrate a retrieval layer without an LLM requirement. A generated-answer feature is deferred until the retrieval layer is verified and optional local inference is feasible.

## Local architecture

- FastAPI service in Python 3.11 and typed domain interfaces.
- PostgreSQL for metadata, normalized identities, sync checkpoints, source versions and transactional change events; local Docker Compose for integrations.
- OpenSearch for lexical and vector indexes, using an explicit mapping. Use BM25 first, local sentence-transformer embeddings later; choose and pin a modest model suitable for the hardware and validate vector dimensions. Implement reciprocal rank fusion and a configurable optional reranking stage. Do not assume the managed service exposes every local plugin.
- Background indexing worker; initially use a PostgreSQL outbox with leases or job claims and retries, without the need for paid infrastructure. Idempotent upserts and version ordering; deletions get explicit tombstones and reconciliation.
- Next.js/TypeScript UI after backend correctness, using Node 22.
- OpenTelemetry/Prometheus instrumentation when the system has actual workloads.

## Retrieval security and freshness semantics

- The server resolves workspace, principal and groups. Client-provided roles or headers cannot grant access.
- Scope every read and index query to the authorized corpus or tenant. Apply coarse authorization filters before retrieval. Check candidate document existence, authorization and revision against authoritative state before returning content. Suppress denied or unverifiable documents, including snippets, counts, citations and logs where appropriate.
- Revoke access promptly after the authoritative access change is known. Test the stale-index window explicitly. Provide the defined guarantee for the simulator/consistent authority only; source systems with delayed or unavailable authorization checks require fail-closed or clearly excluded behavior.
- Use version-aware indexing and idempotent events: duplicate and late events cannot restore older content. A deletion or revocation must not be bypassed by an old cache entry. Avoid cross-principal caches; add them only with reviewed invalidation and bounds.
- Distinguish source updated time, index time, last successful sync, and authority verification time; do not call scheduled syncing instant or real time.
- Keep source connectors, OpenSearch and Postgres credentials behind the API, never in browser assets or logs.

## Experiments

First establish lexical baseline, then compare vector, hybrid, and optional reranked systems on the same corpus, queries and relevance judgments. Evaluate NDCG@10, Recall@10 and MRR where appropriate. Use a licensed public IR benchmark (e.g. a suitable BEIR dataset after license check) and a separately described, hand-reviewed enterprise-like scenario set; mark synthetic judgments and avoid training/tuning on held-out cases. Record the exact dataset version, model and configurations.

Test security: unauthorized results, tenant isolation, revoked group membership, stale indexes, deletions, duplicate/reordered events, source verification failure, and leaked metadata. The target is zero observed unauthorized results in a specified reproducible test suite; never claim universal zero leakage.

Test operations: ingestion lag, successful refreshes, p50/p95/p99 search latency, throughput, errors, retries, and recovery correctness. Report hardware, corpus size, concurrency, warm/cold state and test duration. Test a genuinely multi-node local cluster before making distributed failover or multi-node performance claims. Single-node development and managed free service are valid independent profiles.

## Public deployment

Target zero mandatory infrastructure and model API spend; no paid trial reliance. Validate free hosting compatibility before relying on it. Aiven currently documents a no-card, free OpenSearch plan with 4 GB RAM and 20 GB storage, limited security features and possible inactivity shutdown; use server-side app authorization, never expose admin credentials, restrict access, and treat availability as best effort. Consider Render free API hosting (cold starts and resource caps), scheduled GitHub Actions for real incremental sync (rate limits, delays, and inactivity rules), and a permanent static GitHub Pages showcase if live free deployment is unavailable. Public deployment is read-only for real public sources, with bounded inputs, rate limits, and clearly isolated simulated scenarios. Test query embedding feasibility on the selected free runtime before promising semantic search availability.

Out of scope for the core MVP: hundreds of connectors, real private enterprise tenants, organization-wide SSO, exact parity with Glean/Onyx, automatic actions in external systems, paid LLM or hosting calls. Cross-source entity linking, conflict detection and MCP integration follow core validation.

## Production-oriented engineering requirement

The owner explicitly requires production-level engineering standards. Apply them incrementally and verify them in the relevant phase: typed and versioned interfaces, configuration validation, least privilege and tenant isolation, reproducible dependency builds, schema/index migrations and rollback plans, bounded requests and concurrency, timeouts and retries, idempotent change processing, structured redacted logs and metrics, health/readiness checks, CI, defense-in-depth tests, fault injection, backup/restore and operational documentation. Define realistic latency, freshness and availability objectives as test targets and publish measured outcomes with workload and topology. Document the security assumptions, free-hosting restrictions and remaining risks. Describe the project as production-oriented until an actual production launch and its required operational assurances have been independently established.
