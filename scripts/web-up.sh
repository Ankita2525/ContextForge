#!/usr/bin/env bash
# Start ContextForge's local stack for the web UI: its own Docker services (PostgreSQL, OpenSearch),
# the API (loopback :8000) and the Next.js web app (loopback :3000). Only ContextForge processes
# are started, tracked in data/local/run/*.pid and stopped by scripts/web-down.sh. Nothing is
# exposed beyond 127.0.0.1, no tunnel is opened, and no unrelated service is touched.
#
# Usage: scripts/web-up.sh [--dev] [--sandbox] [--no-docker] [--rebuild]
#   --dev        run `next dev` (hot reload) instead of the production build
#   --sandbox    enable the synthetic sandbox tab (CONTEXTFORGE_WEB_SANDBOX=true; local profile only)
#   --no-docker  skip `docker compose up` (services already running)
#   --rebuild    force a fresh production build
set -euo pipefail
cd "$(dirname "$0")/.."

DEV=0; SANDBOX=0; DOCKER=1; REBUILD=0
for a in "$@"; do
  case "$a" in
    --dev) DEV=1 ;; --sandbox) SANDBOX=1 ;; --no-docker) DOCKER=0 ;; --rebuild) REBUILD=1 ;;
    -h|--help) sed -n 2,13p "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

API_PORT=8000; WEB_PORT=3000
RUN=data/local/run; mkdir -p "$RUN"

# Project-local Node 22 (do not change global software).
if ! node -v 2>/dev/null | grep -q '^v22\.'; then
  if [ -x /opt/homebrew/opt/node@22/bin/node ]; then export PATH="/opt/homebrew/opt/node@22/bin:$PATH"; fi
fi
node -v | grep -q '^v22\.' || { echo "error: Node 22 is required (see web/.nvmrc)" >&2; exit 1; }

port_busy() { lsof -iTCP:"$1" -sTCP:LISTEN -n -P >/dev/null 2>&1; }
alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }
wait_http() { # url, seconds
  for _ in $(seq 1 "$(( $2 * 2 ))"); do curl -sf "$1" >/dev/null 2>&1 && return 0; sleep 0.5; done; return 1
}

if [ "$DOCKER" = 1 ]; then
  echo "• starting ContextForge's Docker services (PostgreSQL, OpenSearch)…"
  docker compose up -d --wait >/dev/null
fi

# ---- API -------------------------------------------------------------------------------------
if alive "$RUN/api.pid"; then
  echo "• API already started by this script (pid $(cat "$RUN/api.pid"))"
elif port_busy "$API_PORT"; then
  if curl -sf "http://127.0.0.1:$API_PORT/healthz" | grep -q '"status":"ok"'; then
    echo "• a ContextForge-style API is already answering on :$API_PORT (not started by this script; left alone)"
  else
    echo "error: port $API_PORT is in use by something else; stop it or free the port" >&2; exit 1
  fi
else
  echo "• starting the API on 127.0.0.1:${API_PORT}…"
  nohup .venv/bin/contextforge serve > "$RUN/api.log" 2>&1 &
  echo $! > "$RUN/api.pid"
fi
wait_http "http://127.0.0.1:$API_PORT/readyz" 90 || { echo "error: API did not become ready (see $RUN/api.log)" >&2; exit 1; }

# ---- Web -------------------------------------------------------------------------------------
cd web
[ -d node_modules ] || { echo "• installing web dependencies from the lockfile…"; npm ci --no-fund --no-audit >/dev/null; }
cd ..
if alive "$RUN/web.pid"; then
  echo "• web app already started by this script (pid $(cat "$RUN/web.pid"))"
else
  port_busy "$WEB_PORT" && { echo "error: port $WEB_PORT is in use; stop it or free the port" >&2; exit 1; }
  export CONTEXTFORGE_API_BASE="http://127.0.0.1:$API_PORT"
  [ "$SANDBOX" = 1 ] && export CONTEXTFORGE_WEB_SANDBOX=true
  cd web
  if [ "$DEV" = 1 ]; then
    echo "• starting the web app in dev mode on 127.0.0.1:${WEB_PORT}…"
    nohup npm run dev > "../$RUN/web.log" 2>&1 &
  else
    if [ "$REBUILD" = 1 ] || [ ! -d .next ]; then echo "• building the web app…"; npm run build > "../$RUN/web-build.log" 2>&1 || { echo "error: build failed (see $RUN/web-build.log)" >&2; exit 1; }; fi
    echo "• starting the web app on 127.0.0.1:${WEB_PORT}…"
    nohup npm run start > "../$RUN/web.log" 2>&1 &
  fi
  echo $! > "../$RUN/web.pid"
  cd ..
fi
wait_http "http://127.0.0.1:$WEB_PORT/api/cf/config" 60 || { echo "error: web app did not answer (see $RUN/web.log)" >&2; exit 1; }

echo
echo "ContextForge is up (loopback only):"
echo "  web  http://127.0.0.1:$WEB_PORT   $([ "$SANDBOX" = 1 ] && echo '(synthetic sandbox tab enabled)' || echo '(sandbox disabled; use --sandbox)')"
echo "  api  http://127.0.0.1:$API_PORT"
echo "Stop with: scripts/web-down.sh   (add --stack to also stop the Docker services; data volumes are kept)"
