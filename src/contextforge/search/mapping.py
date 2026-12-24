"""Explicit, strict index mappings and the record -> document projection.

Two schema generations are kept side by side so the v2 -> v3 migration is a *rebuild into a new
physical index* with an alias swap, and so the old physical index remains a verified rollback
target:

* v2 (Phase 1): lexical fields only. Never changes: it is the rollback target.
* v3 (Phase 2): v2 plus documentation-section fields, ``embedding`` (a ``knn_vector``), the
  model identity of the vectors, and ``*.ident`` sub-fields for an identifier-aware lexical
  experiment. The query used by the original ``bm25`` arm is unchanged and does not touch them.

The physical index is ``<alias>-v<schema_version>``. The embedding model/dimension a v3 index was
built for is recorded in ``_meta.embedding`` and checked before any vector query is served.
"""

from __future__ import annotations

from typing import Any

from contextforge.domain import (
    RECORD_SCHEMA_VERSION,
    SANDBOX_SOURCE_TYPES,
    StoredRecord,
)
from contextforge.sources import RIGHTS_LOCAL_ONLY, RIGHTS_SYNTHETIC

INDEX_SCHEMA_VERSION = 3  # current generation; 2 stays supported as the rollback generation
SUPPORTED_INDEX_VERSIONS = (2, 3)

_KEYWORD = {"type": "keyword"}
_KEYWORD_NOINDEX = {"type": "keyword", "index": False, "doc_values": False, "ignore_above": 2048}

PROPERTIES_V2: dict[str, dict[str, Any]] = {
    "record_id": _KEYWORD,
    "source_id": _KEYWORD,
    "source_key": _KEYWORD,
    "source_type": _KEYWORD,
    "source_url": _KEYWORD_NOINDEX,
    "title": {"type": "text", "analyzer": "english"},
    "content": {"type": "text", "analyzer": "english"},
    "source_updated_at": {"type": "date"},
    "indexed_at": {"type": "date"},
    "source_version": _KEYWORD,
    "version_seq": {"type": "long"},
    "content_hash": _KEYWORD,
    "tombstoned": {"type": "boolean"},
    "corpus_id": _KEYWORD,
    "visibility": _KEYWORD,
    "access_model": _KEYWORD,
    "acl_principals": _KEYWORD,  # reserved for Phase 4; always empty for the public corpus
    "repository_license_spdx": _KEYWORD,
    "repository_license_url": _KEYWORD_NOINDEX,
    "attribution": {"type": "keyword", "index": False, "doc_values": False, "ignore_above": 512},
    "schema_version": {"type": "integer"},
    # source-specific, non-personal facets
    "repo": _KEYWORD,
    "number": {"type": "integer"},
    "state": _KEYWORD,
    "labels": _KEYWORD,
    "comments": {"type": "integer"},
    "content_truncated": {"type": "boolean"},
}

EMBEDDING_DIM = 384  # BAAI/bge-small-en-v1.5; validated against the model spec at startup

_IDENT = {"ident": {"type": "text", "analyzer": "cf_ident", "search_analyzer": "cf_ident_query"}}

PROPERTIES_V3: dict[str, dict[str, Any]] = {
    **PROPERTIES_V2,
    "title": {"type": "text", "analyzer": "english", "fields": _IDENT},
    "content": {"type": "text", "analyzer": "english", "fields": _IDENT},
    # documentation-section provenance (null for issues)
    "parent_id": _KEYWORD,  # the *document*: the evaluation/aggregation unit
    "path": _KEYWORD,
    "anchor": _KEYWORD,
    "part": {"type": "integer"},
    "section_index": {"type": "integer"},
    "blob_sha": _KEYWORD,
    "commit": _KEYWORD,
    "rights_status": _KEYWORD,
    "content_license_spdx": _KEYWORD,
    # derived vector + the identity of the model that made it
    "embedding_model": _KEYWORD,
    "embedding_fingerprint": {
        "type": "keyword",
        "index": False,
        "doc_values": False,
        "ignore_above": 128,
    },
    "embedding": {
        "type": "knn_vector",
        "dimension": EMBEDDING_DIM,
        "method": {
            "name": "hnsw",
            "space_type": "cosinesimil",
            "engine": "lucene",
            "parameters": {"m": 16, "ef_construction": 128},
        },
    },
}

PROPERTIES = PROPERTIES_V3  # current generation (kept for importers of the old name)

_ANALYSIS: dict[str, Any] = {
    "filter": {
        "cf_wdg": {
            "type": "word_delimiter_graph",
            "preserve_original": True,
            "split_on_case_change": True,
            "split_on_numerics": False,
            "generate_word_parts": True,
            "generate_number_parts": True,
            "catenate_words": False,
            "catenate_numbers": False,
            "catenate_all": False,
        }
    },
    "analyzer": {
        "cf_ident": {
            "type": "custom",
            "tokenizer": "whitespace",
            "filter": ["cf_wdg", "flatten_graph", "lowercase"],
        },
        "cf_ident_query": {
            "type": "custom",
            "tokenizer": "whitespace",
            "filter": ["cf_wdg", "lowercase"],
        },
    },
}


def properties_for(version: int) -> dict[str, dict[str, Any]]:
    if version == 2:
        return PROPERTIES_V2
    if version == 3:
        return PROPERTIES_V3
    raise ValueError(f"unsupported index schema version {version}")


def index_body(
    version: int = INDEX_SCHEMA_VERSION,
    model_key: str | None = None,
    shards: int = 1,
    replicas: int = 0,
) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "number_of_shards": shards,
        "number_of_replicas": replicas,  # 0 on the single-node dev profile; no HA claim there
        "refresh_interval": "1s",
        "max_result_window": 1000,
    }
    meta: dict[str, Any] = {
        "index_schema_version": version,
        "record_schema_version": RECORD_SCHEMA_VERSION,
    }
    body: dict[str, Any] = {"settings": {"index": settings}}
    if version >= 3:
        settings["knn"] = True
        settings["analysis"] = _ANALYSIS
        meta["embedding"] = {
            "model_key": model_key,
            "dimension": EMBEDDING_DIM,
            "space_type": "cosinesimil",
            "engine": "lucene",
        }
    body["mappings"] = {
        "dynamic": "strict",  # unknown fields are rejected, never silently mapped
        "_meta": meta,
        "properties": properties_for(version),
    }
    return body


def mapping_drift(
    actual_mappings: dict[str, Any], version: int = INDEX_SCHEMA_VERSION
) -> list[str]:
    """Compare a live ``mappings`` object with the expected one. Returns human-readable drift."""
    problems: list[str] = []
    if actual_mappings.get("dynamic") != "strict":
        problems.append(f"dynamic is {actual_mappings.get('dynamic')!r}, expected 'strict'")
    meta = actual_mappings.get("_meta") or {}
    if meta.get("index_schema_version") != version:
        problems.append(
            f"index_schema_version is {meta.get('index_schema_version')!r}, expected {version}"
        )
    expected_props = properties_for(version)
    actual = actual_mappings.get("properties") or {}
    for name, expected in expected_props.items():
        got = actual.get(name)
        if got is None:
            problems.append(f"missing field {name!r}")
            continue
        for key, value in expected.items():
            if got.get(key) != value:
                problems.append(f"field {name!r}: {key} is {got.get(key)!r}, expected {value!r}")
    for name in sorted(set(actual) - set(expected_props)):
        problems.append(f"unexpected field {name!r}")
    return problems


def settings_drift(actual_settings: dict[str, Any], version: int) -> list[str]:
    """Index-level settings that the mapping depends on (k-NN switch, analyzers)."""
    if version < 3:
        return []
    index = (actual_settings.get("index") or {}) if actual_settings else {}
    problems: list[str] = []
    if str(index.get("knn")).lower() != "true":
        problems.append("index.knn is not enabled")
    analyzers = ((index.get("analysis") or {}).get("analyzer")) or {}
    for name in _ANALYSIS["analyzer"]:
        if name not in analyzers:
            problems.append(f"analyzer {name!r} is missing")
    return problems


def record_facets(record: StoredRecord) -> dict[str, Any]:
    d = record.draft
    x = d.extra
    return {
        "parent_id": x.get("parent_id"),
        "path": x.get("path"),
        "anchor": x.get("anchor"),
        "part": x.get("part"),
        "section_index": x.get("section_index"),
        "blob_sha": x.get("blob_sha"),
        "commit": x.get("commit"),
        "rights_status": x.get("rights_status")
        or (
            RIGHTS_SYNTHETIC
            if d.source_type in SANDBOX_SOURCE_TYPES
            else RIGHTS_LOCAL_ONLY  # never upgrade a record without an explicit rights review
        ),
        "content_license_spdx": x.get("content_license_spdx"),
    }


def to_document(
    record: StoredRecord,
    *,
    version: int = INDEX_SCHEMA_VERSION,
    embedding: list[float] | None = None,
    embedding_model: str | None = None,
    embedding_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Project an authority record into an index document (derived, rebuildable)."""
    d = record.draft
    x = d.extra
    doc: dict[str, Any] = {
        "record_id": str(record.record_id),
        "source_id": d.source_id,
        "source_key": d.source_key,
        "source_type": d.source_type.value,
        "source_url": d.source_url,
        "title": d.title,
        "content": d.content,
        "source_updated_at": d.source_updated_at.isoformat() if d.source_updated_at else None,
        "indexed_at": None,  # stamped by the backend at write time
        "source_version": d.source_version,
        "version_seq": record.version_seq,
        "content_hash": record.content_hash,
        "tombstoned": record.tombstoned,
        "corpus_id": d.corpus_id,
        "visibility": d.visibility.value,
        "access_model": d.access_model.value,
        "acl_principals": list(d.acl_principals),
        "repository_license_spdx": d.repository_license_spdx,
        "repository_license_url": d.repository_license_url,
        "attribution": d.attribution,
        "schema_version": RECORD_SCHEMA_VERSION,
        "repo": x.get("repo"),
        "number": x.get("number"),
        "state": x.get("state"),
        "labels": x.get("labels", []),
        "comments": x.get("comments", 0),
        "content_truncated": bool(x.get("content_truncated", False)),
    }
    if version >= 3:
        doc.update(record_facets(record))
        doc["embedding_model"] = embedding_model if embedding is not None else None
        doc["embedding_fingerprint"] = embedding_fingerprint if embedding is not None else None
        if embedding is not None:
            doc["embedding"] = embedding  # absent (not null) when there is no vector
    return doc
