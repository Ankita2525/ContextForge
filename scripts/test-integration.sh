#!/usr/bin/env bash
# Runs the integration suite against the compose PostgreSQL + OpenSearch (needs Docker).
# Creates a separate *_test database (the suite wipes its public schema) and uses throw-away
# cf-test-* OpenSearch indexes; your development data is not touched.
set -euo pipefail
cd "$(dirname "$0")/.."

# Read only the keys we need from .env. Do NOT `source` it: it is a pydantic dotenv file
# (JSON values such as CONTEXTFORGE_GITHUB_REPOS=["..."]) and the shell would strip the quotes.
env_get() { grep -E "^$1=" .env | head -n1 | cut -d= -f2- || true; }
POSTGRES_USER="$(env_get POSTGRES_USER)"; POSTGRES_USER="${POSTGRES_USER:-contextforge}"
POSTGRES_PASSWORD="$(env_get POSTGRES_PASSWORD)"
POSTGRES_PORT="$(env_get POSTGRES_PORT)"; POSTGRES_PORT="${POSTGRES_PORT:-15432}"
OPENSEARCH_PORT="$(env_get OPENSEARCH_PORT)"; OPENSEARCH_PORT="${OPENSEARCH_PORT:-9200}"
if [ -z "${POSTGRES_PASSWORD}" ]; then
  echo "error: POSTGRES_PASSWORD missing from .env (run scripts/dev-up.sh first)" >&2
  exit 1
fi
export POSTGRES_PASSWORD

docker compose up -d --wait
docker compose exec -T postgres psql -U "${POSTGRES_USER}" -d postgres -Atc \
  "SELECT 1 FROM pg_database WHERE datname='contextforge_test'" | grep -q 1 \
  || docker compose exec -T postgres createdb -U "${POSTGRES_USER}" contextforge_test

export CONTEXTFORGE_TEST_DATABASE_URL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:${POSTGRES_PORT}/contextforge_test"
export CONTEXTFORGE_TEST_OPENSEARCH_URL="http://127.0.0.1:${OPENSEARCH_PORT}"
uv run pytest -m integration -o addopts='' -v "$@"
