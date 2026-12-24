#!/usr/bin/env bash
# Controlled freshness/recovery measurement against the DEDICATED test database and a disposable
# index (never the development corpus). Needs the local Docker stack and the cached model.
set -euo pipefail
cd "$(dirname "$0")/.."
env_get() { grep -E "^$1=" .env | head -n1 | cut -d= -f2- || true; }
U="$(env_get POSTGRES_USER)"; U="${U:-contextforge}"; P="$(env_get POSTGRES_PASSWORD)"
PP="$(env_get POSTGRES_PORT)"; PP="${PP:-15432}"; OP="$(env_get OPENSEARCH_PORT)"; OP="${OP:-9200}"
export CONTEXTFORGE_TEST_DATABASE_URL="postgresql://${U}:${P}@127.0.0.1:${PP}/contextforge_test"
export CONTEXTFORGE_TEST_OPENSEARCH_URL="http://127.0.0.1:${OP}"
uv run python scripts/measure_freshness.py "$@"
