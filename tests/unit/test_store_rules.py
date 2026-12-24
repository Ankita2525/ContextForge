"""Pure ordering rules of the authority store (no database)."""

from datetime import UTC, datetime, timedelta

from contextforge.db.store import ApplyOutcome, _classify
from tests.unit.test_domain import draft

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def existing(d, ts=T0, version=None, h=None):
    return {
        "source_version": version or d.source_version,
        "content_hash": h or d.content_hash(),
        "source_updated_at": ts,
    }


def test_same_version_same_hash_is_duplicate() -> None:
    d = draft()
    assert _classify(existing(d), d, d.content_hash()) is ApplyOutcome.DUPLICATE


def test_same_version_different_hash_is_conflict_not_silently_accepted() -> None:
    d = draft()
    assert _classify(existing(d, h="0" * 64), d, d.content_hash()) is ApplyOutcome.CONFLICT


def test_older_timestamp_is_stale() -> None:
    d = draft(source_version="v1", source_updated_at=T0)
    assert (
        _classify(existing(d, ts=T0 + timedelta(days=1), version="v2"), d, "h")
        is ApplyOutcome.STALE
    )


def test_newer_timestamp_is_applied() -> None:
    d = draft(source_version="v2", source_updated_at=T0 + timedelta(days=1))
    assert _classify(existing(d, ts=T0, version="v1"), d, "h") is None


def test_equal_timestamps_with_different_versions_cannot_be_ordered() -> None:
    d = draft(source_version="v2", source_updated_at=T0)
    assert _classify(existing(d, ts=T0, version="v1"), d, "h") is ApplyOutcome.CONFLICT


def test_missing_timestamps_cannot_be_ordered() -> None:
    d = draft(source_version="v2", source_updated_at=None)
    assert _classify(existing(d, ts=T0, version="v1"), d, "h") is ApplyOutcome.CONFLICT
