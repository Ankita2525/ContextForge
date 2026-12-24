#!/usr/bin/env bash
# Stop only the processes started by scripts/web-up.sh. Docker services are stopped only with
# --stack (`docker compose stop`): volumes and data are never removed by this script.
set -euo pipefail
cd "$(dirname "$0")/.."
RUN=data/local/run
for name in web api; do
  f="$RUN/$name.pid"
  if [ -f "$f" ]; then
    pid="$(cat "$f")"
    if kill -0 "$pid" 2>/dev/null; then
      # npm starts a child (next): stop the whole process group of the recorded pid.
      pkill -P "$pid" 2>/dev/null || true
      kill "$pid" 2>/dev/null || true
      echo "stopped $name (pid $pid)"
    fi
    rm -f "$f"
  fi
done
if [ "${1:-}" = "--stack" ]; then docker compose stop >/dev/null && echo "stopped Docker services (volumes kept)"; fi
