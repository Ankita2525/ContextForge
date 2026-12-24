import type { Failure } from "./client";

/** Human wording per failure kind. Authority failure is deliberately distinct from semantic
 * degradation: ContextForge never falls back to unverified results. */
export function failureText(f: Failure): { title: string; body: string } {
  switch (f.kind) {
    case "authority_unavailable":
      return {
        title: "Verification is unavailable",
        body: "The search service could not verify results against its source of record, so it returned nothing rather than unverified results. Nothing was shown and no fallback was used. Try again shortly.",
      };
    case "semantic_unavailable":
      return {
        title: "Semantic search is unavailable",
        body: "The embedding model or vector index cannot serve this mode right now. Choose Keyword, or tick “fall back to keyword” to get results that are explicitly labelled as keyword results.",
      };
    case "rate_limited":
      return { title: "Too many searches at once", body: "The local API is limiting concurrent searches. Wait a moment and try again." };
    case "timeout":
      return { title: "The search timed out", body: "The API did not answer in time. Nothing partial is shown. Try again, or use a shorter query." };
    case "invalid":
      return { title: "That request was not accepted", body: f.detail ? `The API said: ${f.detail}.` : "Check the query and options and try again." };
    case "auth":
      return { title: "Authentication required", body: "The session token was not accepted (missing, malformed, expired, revoked or deactivated). It has been cleared." };
    case "disabled":
      return { title: "The sandbox is not enabled", body: "Start the web server with CONTEXTFORGE_WEB_SANDBOX=true on a local profile to use it." };
    case "unreachable":
      return { title: "The ContextForge API is not reachable", body: "Start it with scripts/web-up.sh (or `contextforge serve`) and retry." };
    case "network":
      return { title: "Network error", body: "The browser could not reach the local web server." };
    case "bad_response":
      return { title: "Unexpected response", body: "The response did not match the expected contract, so it was discarded rather than displayed." };
    case "aborted":
      return { title: "Cancelled", body: "" };
    default:
      return { title: "Something went wrong", body: "The server reported an internal error. Nothing was shown." };
  }
}
