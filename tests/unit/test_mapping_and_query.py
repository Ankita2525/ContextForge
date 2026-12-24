import copy
import uuid
from datetime import UTC, datetime

import pytest

from contextforge.domain import RecordDraft, SourceType, StoredRecord
from contextforge.search.backend import BackendError, PublicSearchQuery, ScopeViolation
from contextforge.search.mapping import (
    PROPERTIES_V2,
    PROPERTIES_V3,
    index_body,
    mapping_drift,
    to_document,
)
from contextforge.search.opensearch_backend import build_public_query, parse_hit


def stored(**over: object) -> StoredRecord:
    d = RecordDraft(
        source_id="github_issue:fastapi/fastapi#1",
        source_key="github:fastapi/fastapi",
        source_type=SourceType.GITHUB_ISSUE,
        source_url="https://github.com/fastapi/fastapi/issues/1",
        title="Title",
        content="Body",
        source_updated_at=datetime(2026, 1, 1, tzinfo=UTC),
        source_version="2026-01-01T00:00:00Z",
        repository_license_spdx="MIT",
        repository_license_url="https://example.test/LICENSE",
        attribution="a",
        extra={"repo": "fastapi/fastapi", "number": 1, "state": "open", "labels": ["x"]},
    )
    return StoredRecord(
        record_id=d.record_id,
        draft=d,
        content_hash=d.content_hash(),
        version_seq=3,
        ingested_at=datetime(2026, 1, 2, tzinfo=UTC),
        **over,  # type: ignore[arg-type]
    )


def test_mapping_is_strict_and_versioned() -> None:
    body = index_body()["mappings"]
    assert body["dynamic"] == "strict"
    assert body["_meta"]["index_schema_version"] == 3
    assert "acl_principals" in body["properties"]  # reserved ACL metadata is mapped explicitly
    assert "license_spdx" not in body["properties"]  # only repository_* licence fields exist
    assert body["properties"]["repository_license_spdx"] == {"type": "keyword"}
    emb = body["properties"]["embedding"]
    assert emb["type"] == "knn_vector" and emb["dimension"] == 384
    assert emb["method"]["space_type"] == "cosinesimil" and emb["method"]["engine"] == "lucene"
    assert index_body()["settings"]["index"]["knn"] is True


def test_v2_generation_is_kept_exactly_as_the_rollback_target() -> None:
    v2 = index_body(2)
    assert v2["mappings"]["_meta"]["index_schema_version"] == 2
    assert set(v2["mappings"]["properties"]) == set(PROPERTIES_V2)
    assert "embedding" not in v2["mappings"]["properties"] and "knn" not in v2["settings"]["index"]
    assert mapping_drift(v2["mappings"], 2) == []
    assert any("index_schema_version" in p for p in mapping_drift(v2["mappings"], 3))


def test_document_fields_match_mapping_exactly() -> None:
    # Guards projection/mapping drift: a field added to one but not the other fails here.
    # The vector field is present only when a verified vector accompanies the record.
    assert set(to_document(stored())) == set(PROPERTIES_V3) - {"embedding"}
    with_vec = to_document(
        stored(), embedding=[0.0] * 384, embedding_model="m", embedding_fingerprint="f"
    )
    assert set(with_vec) == set(PROPERTIES_V3)
    assert set(to_document(stored(), version=2)) == set(PROPERTIES_V2)


def test_document_carries_scope_and_version_fields_and_no_personal_fields() -> None:
    doc = to_document(stored())
    assert doc["corpus_id"] == "public" and doc["visibility"] == "public"
    assert doc["tombstoned"] is False and doc["version_seq"] == 3
    assert doc["acl_principals"] == []  # public records carry no ACL
    assert not {"author", "user", "login", "email"} & set(doc)


def test_drift_detection_reports_each_kind_of_drift() -> None:
    good = copy.deepcopy(index_body()["mappings"])
    assert mapping_drift(good) == []

    missing = copy.deepcopy(good)
    del missing["properties"]["title"]
    assert any("missing field 'title'" in p for p in mapping_drift(missing))

    changed = copy.deepcopy(good)
    changed["properties"]["version_seq"]["type"] = "integer"
    assert any("version_seq" in p for p in mapping_drift(changed))

    extra = copy.deepcopy(good)
    extra["properties"]["sneaky"] = {"type": "text"}
    assert any("unexpected field 'sneaky'" in p for p in mapping_drift(extra))

    dynamic = copy.deepcopy(good)
    dynamic["dynamic"] = "true"
    assert any("dynamic" in p for p in mapping_drift(dynamic))

    old = copy.deepcopy(good)
    old["_meta"]["index_schema_version"] = 0
    assert any("index_schema_version" in p for p in mapping_drift(old))


def test_drift_tolerates_server_added_defaults() -> None:
    good = copy.deepcopy(index_body()["mappings"])
    good["properties"]["title"]["extra_server_default"] = "x"
    assert mapping_drift(good) == []


def filters(body: dict) -> list[dict]:
    return body["query"]["bool"]["filter"]


def test_public_scope_filters_are_always_present() -> None:
    body = build_public_query(PublicSearchQuery(text="x", limit=5), 1000)
    assert {"term": {"corpus_id": "public"}} in filters(body)
    assert {"term": {"visibility": "public"}} in filters(body)
    assert {"term": {"tombstoned": False}} in filters(body)


def test_optional_filters_only_add_never_replace_scope() -> None:
    q = PublicSearchQuery(
        text="x", limit=5, repo="fastapi/fastapi", state="open", source_type="github_issue"
    )
    f = filters(build_public_query(q, 1000))
    assert len(f) == 6
    assert {"term": {"corpus_id": "public"}} in f


def test_user_text_cannot_inject_query_syntax() -> None:
    evil = 'corpus_id:other OR * AND NOT tombstoned:true "{"bool":{}}'
    body = build_public_query(PublicSearchQuery(text=evil, limit=1), 1000)
    must = body["query"]["bool"]["must"]
    assert list(must[0]) == ["multi_match"]  # not query_string / simple_query_string
    assert must[0]["multi_match"]["query"] == evil
    assert "query_string" not in str(body)


def test_query_is_bounded_and_deterministic() -> None:
    body = build_public_query(PublicSearchQuery(text="x", limit=7, offset=3), 2500)
    assert body["size"] == 7 and body["from"] == 3 and body["timeout"] == "2500ms"
    assert body["sort"][-1] == {"record_id": "asc"}
    assert body["highlight"]["encoder"] == "html"


def raw_hit(**src: object) -> dict:
    base = {
        "record_id": str(uuid.uuid4()),
        "source_id": "github_issue:fastapi/fastapi#1",
        "source_type": "github_issue",
        "title": "T <b>x</b>",
        "content": "body <script>alert(1)</script> text",
        "source_url": "https://github.com/fastapi/fastapi/issues/1",
        "source_version": "v",
        "version_seq": 2,
        "repository_license_spdx": "MIT",
        "repository_license_url": "https://example.test/LICENSE",
        "attribution": "a",
        "acl_principals": [],
        "corpus_id": "public",
        "visibility": "public",
        "tombstoned": False,
        "source_updated_at": "2026-01-01T00:00:00+00:00",
        "indexed_at": "2026-01-02T00:00:00+00:00",
    }
    base.update(src)
    return {"_score": 1.5, "_source": base}


@pytest.mark.parametrize(
    "violation",
    [
        {"corpus_id": "tenant-a"},
        {"visibility": "restricted"},
        {"tombstoned": True},
        {"tombstoned": None},
        {"corpus_id": None},
        {"acl_principals": ["user:alice"]},
    ],
)
def test_out_of_scope_hits_raise_instead_of_being_silently_dropped(violation: dict) -> None:
    with pytest.raises(ScopeViolation) as exc:
        parse_hit(raw_hit(**violation, record_id="SECRET-RECORD-ID", title="SECRET-TITLE"))
    assert "SECRET" not in str(exc.value)  # nothing from the document is surfaced
    assert parse_hit(raw_hit()).source_id == "github_issue:fastapi/fastapi#1"


def test_malformed_hits_are_a_safe_backend_error() -> None:
    raw = raw_hit()
    del raw["_source"]["source_url"]
    with pytest.raises(BackendError) as exc:
        parse_hit(raw)
    assert "malformed" in str(exc.value) and "fastapi" not in str(exc.value)
    with pytest.raises(BackendError):
        parse_hit({"_score": 1.0})


def test_fallback_snippet_is_html_escaped() -> None:
    hit = parse_hit(raw_hit())
    assert "<script>" not in hit.snippet_html
    assert "&lt;script&gt;" in hit.snippet_html
    assert hit.title == "T <b>x</b>"  # plain text field; consumers must escape


def test_highlight_is_used_when_present() -> None:
    raw = raw_hit()
    raw["highlight"] = {"content": ["a <mark>hit</mark> here"]}
    hit = parse_hit(raw)
    assert hit.snippet_html == "a <mark>hit</mark> here"
    assert hit.score == 1.5 and hit.version_seq == 2


# ----------------------------------------------------------------------- Phase 2: vector arm
from contextforge.search.backend import PublicVectorQuery  # noqa: E402
from contextforge.search.opensearch_backend import build_vector_query, scope_filters  # noqa: E402


def test_vector_query_applies_the_same_scope_filters_inside_the_knn_search() -> None:
    vq = PublicVectorQuery(vector=tuple([0.1] * 384), model_key="m", depth=50, repo="r/r",
                           state="open", source_type="doc_section")  # fmt: skip
    body = build_vector_query(vq, 1500)
    knn = body["query"]["knn"]["embedding"]
    lexical = build_public_query(
        PublicSearchQuery(text="x", limit=5, repo="r/r", state="open", source_type="doc_section"),
        1500,
    )
    assert knn["filter"]["bool"]["filter"] == filters(lexical)  # identical final eligibility
    assert knn["k"] == 50 and body["size"] == 50 and body["track_total_hits"] is False
    assert {"term": {"corpus_id": "public"}} in knn["filter"]["bool"]["filter"]
    assert {"term": {"tombstoned": False}} in knn["filter"]["bool"]["filter"]
    assert body["sort"][-1] == {"record_id": "asc"}  # deterministic tie-break


def test_scope_filters_are_constants_that_optional_filters_can_only_narrow() -> None:
    base = scope_filters(None, None, None)
    assert len(base) == 3
    assert scope_filters("a/b", "open", "doc_section")[:3] == base
    assert len(scope_filters("a/b", "open", "doc_section")) == 6


def test_raw_vectors_are_never_requested_back_from_the_engine() -> None:
    lex = build_public_query(PublicSearchQuery(text="x", limit=5), 1000)
    vec = build_vector_query(
        PublicVectorQuery(vector=tuple([0.0] * 384), model_key="m", depth=5), 1000
    )
    for body in (lex, vec):
        assert body["_source"] == {"excludes": ["embedding"]}


def test_ident_variant_only_changes_the_searched_fields() -> None:
    std = build_public_query(PublicSearchQuery(text="x", limit=5), 1000)
    ident = build_public_query(PublicSearchQuery(text="x", limit=5, lexical_variant="ident"), 1000)
    mm = lambda b: b["query"]["bool"]["must"][0]["multi_match"]  # noqa: E731
    assert mm(std)["fields"] == ["title^2", "content"]  # the unchanged Phase 1 baseline
    assert mm(ident)["fields"] == ["title.ident^2", "content.ident"]
    assert filters(std) == filters(ident) and std["sort"] == ident["sort"]


def test_hit_parsing_carries_documentation_provenance_and_tolerates_v2_documents() -> None:
    doc = raw_hit(parent_id="doc:r:p.md", path="p.md", anchor="a", rights_status="licensed_reviewed",
                  content_license_spdx="MIT")  # fmt: skip
    h = parse_hit(doc)
    assert (h.parent_id, h.path, h.anchor, h.rights_status, h.content_license_spdx) == (
        "doc:r:p.md", "p.md", "a", "licensed_reviewed", "MIT",
    )  # fmt: skip
    old = parse_hit(raw_hit())  # a v2 document has none of the v3 fields
    assert old.parent_id is None and old.rights_status is None


def test_the_vector_field_is_absent_not_null_when_a_record_has_no_embedding() -> None:
    assert "embedding" not in to_document(stored())
    doc = to_document(
        stored(), embedding=[0.1] * 384, embedding_model="m", embedding_fingerprint="f"
    )
    assert doc["embedding_model"] == "m" and len(doc["embedding"]) == 384
    assert doc["rights_status"] == "local_only_unreviewed"  # an issue is never marked as licensed
