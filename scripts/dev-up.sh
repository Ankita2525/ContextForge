#!/usr/bin/env bash
# One-command local start: .env (random password) -> docker compose -> migrate -> index.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! docker info >/dev/null 2>&1; then
  echo "error: the Docker daemon is not reachable. Start Docker Desktop (or your daemon) and retry." >&2
  exit 1
fi

if [ ! -f .env ]; then
  umask 077
  pw="$(openssl rand -hex 16)"
  sed "s/change-me-local-only/${pw}/g" .env.example > .env
  echo "created .env with a generated database password (git-ignored, mode 600)"
fi

docker compose up -d --wait
uv sync --locked
uv run contextforge db migrate
uv run contextforge index create
echo "ready. Next: uv run contextforge ingest github-issues --live && uv run contextforge index sync"
