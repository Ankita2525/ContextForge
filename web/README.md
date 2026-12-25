# ContextForge web (Phase 5)

A local Next.js 16 / React 19 / TypeScript workspace over the **real** ContextForge API. Nothing in
it returns canned results: every query is sent through a narrow same-origin proxy to the FastAPI
service, which verifies each result against PostgreSQL before it is returned.

| Page | What it does |
|---|---|
| `/` Search | BM25 / semantic / hybrid search over the public corpus, section or document granularity, source/repo/state filters, bounded pagination, a ranking inspector (per-arm rank and raw score, RRF terms from the server's `k`, identity, freshness and verification) |
| `/context` Context API explorer | Real `POST /v1/public/context` requests: mode, max items, estimated-token budget, budget accounting, evidence cards, response JSON, copy, placeholder-only curl |
| `/sources` | Sync and readiness status from `/v1/public/sources` and `/readyz`, snapshot/commit facts, licences |
| `/sandbox` | **Synthetic**, local-only, disabled unless enabled: two independent demo-token sessions, permission-filtered search and context evidence, before/after comparison |

## Run it

From the repository root (project-owned ports only, loopback only):

```bash
scripts/web-up.sh --sandbox        # Docker services + API :8000 + web :3000 (omit --sandbox for the public workspace only)
scripts/web-down.sh                # stop the API and web processes it started (add --stack to stop Docker too; volumes are kept)
```

Manually (Node 22, see `.nvmrc`; with Homebrew on macOS it is at `/opt/homebrew/opt/node@22/bin`):

```bash
cd web && npm ci
npm run dev       # hot reload on 127.0.0.1:3000
npm run build && npm run start
npm run check     # lint + typecheck + tests + production build
npm run smoke     # live Chrome smoke test against the running stack (see below)
```

## Configuration (server-side only)

`CONTEXTFORGE_API_BASE` (default `http://127.0.0.1:8000`, loopback enforced), `CONTEXTFORGE_WEB_SANDBOX=true`,
`CONTEXTFORGE_WEB_PROFILE` (`public` forbids the sandbox), `CONTEXTFORGE_WEB_TIMEOUT_MS`. None of these reaches
the browser; the browser learns only whether the sandbox tab is enabled (`GET /api/cf/config`).

## Security model of the proxy (`src/lib/server/proxy.ts`)

* Fixed upstream paths; the browser supplies no URL, host or path. Parameters are validated and re-serialised,
  unknown ones are dropped; context bodies accept exactly `query, mode, max_items, token_budget, allow_degraded`
  (a forged `tenant_id`/`corpus_id`/`groups` is rejected before any upstream call).
* Validated loopback `Host` and exact canonical HTTP `Origin` (scheme, host and port); cross-site requests
  are rejected and browser-supplied forwarded headers are ignored.
* Context request bodies are capped while streaming (4 KiB, 5 s read deadline, strict UTF-8); the declared
  length is an early check, not the only bound. Upstream responses are capped at 2 MiB and share the configured
  fetch/read deadline (15 s default); timeouts are distinct from oversize/transport failures. Redirects refused.
* Responses are never cached (`Cache-Control: no-store` on every API route, no result caching in the client).
* Error statuses/codes must match the known API contract, with fixed safe messages and UUID4-shaped request IDs
  or locally generated replacements. Unexpected error envelopes become generic gateway errors; raw error text,
  exception details, upstream headers and credentials are not reflected (the proxy never logs bodies).
* Identity is resolved by the API. The only credential is an operator-issued demo bearer token typed into the
  sandbox page: sent in a request **header** to the same-origin proxy, held in React state only (password
  input), wiped on reload, navigation, `pagehide`, a rejected request or "Clear token"; never in a URL,
  body, storage, cookie or the HTML. Changing or clearing a token discards that session's results and before/after
  state and cancels its pending requests.
* Strict CSP (`default-src 'self'`, no third-party origins), `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`.

## Rendering safety

API and source text is untrusted. It is rendered as React text nodes; the only markup honoured is the API's
`<mark>` highlight, parsed by an explicit tokeniser (`src/lib/safe.ts`), never `dangerouslySetInnerHTML`
(an ESLint rule forbids it). Links are produced only for `https://github.com/...`; synthetic `.invalid`
sandbox URLs are non-navigable labels; every response is parsed with strict `zod` schemas and a mismatch is
shown as "Unexpected response", never rendered.

## Interface

The system light/dark theme uses a neutral slate palette and a single teal accent. Search has a keyboard
shortcut (Ctrl/Command+K), compact retrieval controls, and a split desktop result/inspection layout. The
Context API, source status and synthetic sandbox have dedicated workspaces. The interface displays actual
source, verification and budget facts, without fabricated metrics.

## Tests

`npm test` (vitest, jsdom, fixtures are test-only): response parsing and unknown/malformed shapes, rendering
safety (XSS, unsafe URLs), controls (mode, granularity, filters), pagination, failure and degraded states,
budget display, request cancellation and late-response races, proxy allowlist/limits/headers/log safety,
sandbox token handling and independent sessions, WCAG AA contrast of the design tokens.
`npm run smoke` drives real Chrome against the live stack (no mocks): three modes x two queries, filters,
inspector, pagination, no-result, Context explorer, sources, mobile layout, keyboard focus, an isolated
API-down server, and the synthetic persona walkthrough with CLI-driven change and revocation. The additional
visual matrix checks the four pages and ranking inspector at desktop (1280×900), mobile (390×844) and narrow
mobile (320×760), with light/dark media and viewport screenshots under the git-ignored `data/local/screens/`.
See the Phase 5 report for actual execution results and browser-environment limitations.
