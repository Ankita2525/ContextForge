"""Independent Phase 6 gate regressions. No network or real credentials."""

from __future__ import annotations

import pytest

from tests.unit.test_profile import cfg


@pytest.mark.parametrize(
    "urls",
    [
        ["http://user:synthetic-secret@127.0.0.1:29200"],
        ["ftp://127.0.0.1:29200"],
    ],
)
def test_all_cluster_urls_reject_invalid_scheme_or_credentials(urls: list[str]) -> None:
    with pytest.raises(ValueError):
        cfg(opensearch_urls=urls)


def test_public_config_rejects_effective_dev_database_with_query_overrides() -> None:
    with pytest.raises(ValueError):
        cfg(
            database_url=(
                "postgresql://cfx:synthetic-secret@127.0.0.1:25432/cf_public"
                "?dbname=contextforge&port=15432"
            )
        )
