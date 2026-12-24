#!/usr/bin/env bash
# Start/stop the documentation-only PUBLIC candidate profile locally: the experiment PostgreSQL +
# single-node index (scripts/exp.sh), the public-profile API on 127.0.0.1:8100 and the web app on
# 127.0.0.1:3100 with CONTEXTFORGE_WEB_PROFILE=public (no sandbox routes, tab or tokens).
# Loopback only, project-owned ports/containers only; the development stack is untouched.
#   scripts/public-profile.sh up [single|cluster]     scripts/public-profile.sh down
set -euo pipefail
cd "$(dirname "$0")/.."
RUN=data/local/run; mkdir -p "$RUN"
if ! node -v 2>/dev/null | grep -q '^v22\.'; then [ -x /opt/homebrew/opt/node@22/bin/node ] && export PATH="/opt/homebrew/opt/node@22/bin:$PATH"; fi
wait_http() { for _ in $(seq 1 "$(( $2 * 2 ))"); do curl -sf "$1" >/dev/null 2>&1 && return 0; sleep 0.5; done; return 1; }
case "${1:-}" in
  up)
    topo="${2:-single}"
    scripts/exp.sh up "$topo" >/dev/null
    ENVF="ops/profiles/phase6/public.$topo.env"
    for p in 8100 3100; do lsof -iTCP:"$p" -sTCP:LISTEN -n -P >/dev/null 2>&1 && { echo "error: port $p is in use" >&2; exit 1; }; done
    CONTEXTFORGE_ENV_FILE="$ENVF" .venv/bin/contextforge profile verify >/dev/null || { echo "error: public profile verification failed" >&2; exit 1; }
    CONTEXTFORGE_ENV_FILE="$ENVF" nohup .venv/bin/contextforge serve > "$RUN/public-api.log" 2>&1 & echo $! > "$RUN/public-api.pid"
    wait_http http://127.0.0.1:8100/readyz 90 || { echo "error: public API not ready (see $RUN/public-api.log)" >&2; exit 1; }
    (cd web && [ -d .next ] || npm run build >/dev/null
     CONTEXTFORGE_API_BASE=http://127.0.0.1:8100 CONTEXTFORGE_WEB_PROFILE=public nohup npx next start --hostname 127.0.0.1 --port 3100 > "../$RUN/public-web.log" 2>&1 & echo $! > "../$RUN/public-web.pid")
    wait_http http://127.0.0.1:3100/api/cf/config 60 || { echo "error: public web not up" >&2; exit 1; }
    echo "public profile up ($topo): web http://127.0.0.1:3100  api http://127.0.0.1:8100 (loopback only)";;
  down)
    for n in public-web public-api; do
      f="$RUN/$n.pid"; [ -f "$f" ] || continue
      pid="$(cat "$f")"; pkill -P "$pid" 2>/dev/null || true; kill "$pid" 2>/dev/null || true; rm -f "$f"; echo "stopped $n"
    done;;
  *) sed -n 2,7p "$0"; exit 2;;
esac
