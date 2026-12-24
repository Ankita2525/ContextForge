import json
import logging

from contextforge.logging_setup import JsonFormatter, redact, redact_text


def render(**extra: object) -> dict[str, object]:
    rec = logging.LogRecord("contextforge.t", logging.INFO, __file__, 1, "msg %s", ("x",), None)
    for k, v in extra.items():
        setattr(rec, k, v)
    return json.loads(JsonFormatter().format(rec))


def test_output_is_json_with_core_fields() -> None:
    out = render(request_id="abc")
    assert out["event"] == "msg x"
    assert out["level"] == "INFO"
    assert out["request_id"] == "abc"
    assert "ts" in out


def test_sensitive_keys_are_redacted() -> None:
    out = render(password="hunter2", github_token="x", authorization="Bearer y", database_url="z")
    assert {out[k] for k in ("password", "github_token", "authorization", "database_url")} == {
        "[REDACTED]"
    }


def test_url_credentials_and_token_shapes_are_redacted_in_values() -> None:
    assert "pw" not in redact_text("connect postgresql://user:pw@host/db failed")
    assert "ghp_" not in redact_text("token ghp_" + "A" * 30 + " leaked")
    assert "github_pat_" not in redact_text("github_pat_" + "B" * 30)


def test_nested_structures_are_redacted() -> None:
    out = redact({"a": {"token": "t", "ok": 1}, "b": ["postgresql://u:p@h/d"]})
    assert out["a"]["token"] == "[REDACTED]"
    assert out["a"]["ok"] == 1
    assert "p@" not in json.dumps(out)


def test_exception_message_is_redacted_and_no_traceback() -> None:
    try:
        raise RuntimeError("failed postgresql://u:topsecret@h/db")
    except RuntimeError:
        import sys

        rec = logging.LogRecord("t", logging.ERROR, __file__, 1, "boom", (), sys.exc_info())
    blob = JsonFormatter().format(rec)
    assert "topsecret" not in blob
    assert "Traceback" not in blob


# ---------------------------------------------------------------- Phase 4 fix: exception safety
def render_exc(exc: BaseException) -> dict[str, object]:
    rec = logging.LogRecord(
        "contextforge.t", logging.ERROR, __file__, 1, "boom", (), (type(exc), exc, None)
    )
    return json.loads(JsonFormatter().format(rec))


def test_arbitrary_exception_text_is_never_logged() -> None:
    canary = "SYNTHETIC_QUERY_CANARY cfs_" + "A" * 43 + " postgresql://u:pw@h/db"
    out = render_exc(RuntimeError(canary))
    blob = json.dumps(out)
    assert out["exc_type"] == "RuntimeError" and "exc_message" not in out
    for fragment in ("CANARY", "cfs_", "pw@"):
        assert fragment not in blob


def test_only_declared_safe_exceptions_contribute_a_redacted_message() -> None:
    from contextforge.retrieval.verify import AuthorityUnavailable
    from contextforge.search.backend import BackendUnavailable

    out = render_exc(BackendUnavailable("search backend is unreachable cfs_" + "B" * 43))
    assert out["exc_type"] == "BackendUnavailable"
    assert "unreachable" in str(out["exc_message"]) and "cfs_" not in json.dumps(out)
    assert render_exc(AuthorityUnavailable("authority unavailable"))["exc_message"] == (
        "authority unavailable"
    )


def test_sqlstate_and_short_codes_are_kept_for_diagnosis() -> None:
    class DbError(Exception):
        sqlstate = "57014"

    class Coded(Exception):
        code = "embedder_unavailable"

    assert render_exc(DbError("secret text"))["exc_sqlstate"] == "57014"
    assert render_exc(Coded("secret text"))["exc_code"] == "embedder_unavailable"

    class Bad(Exception):
        code = "has spaces and a cfs_token"

    assert "exc_code" not in render_exc(Bad("x"))


def test_demo_token_and_bearer_shapes_are_redacted_everywhere() -> None:
    tok = "cfs_" + "Zz9_-" * 8 + "abc"
    assert tok not in redact_text(f"auth failed for {tok}.")
    assert "Zz9" not in redact_text("Authorization: Bearer " + tok)
    assert "abcdefgh12345678" not in redact_text("bearer abcdefgh12345678")
    out = render(note=f"x {tok} y", header="Bearer " + tok)
    assert tok not in json.dumps(out)


def test_third_party_loggers_use_the_redacting_formatter_and_access_log_is_off(
    capsys: "object",
) -> None:
    from contextforge.logging_setup import configure_logging

    configure_logging("DEBUG")
    tok = "cfs_" + "Q" * 43
    logging.getLogger("opensearch").warning("POST http://h:9200/x?q=%s failed", tok)
    logging.getLogger("opensearch").debug("request body with query text SECRET_BODY")
    logging.getLogger("uvicorn.access").info('"GET /v1/public/search?q=SECRET_QUERY HTTP/1.1" 200')
    err = capsys.readouterr().err  # type: ignore[attr-defined]
    assert "[REDACTED]" in err and tok not in err
    assert "SECRET_BODY" not in err and "SECRET_QUERY" not in err  # debug dropped, access disabled
    assert all(ln.startswith("{") for ln in err.splitlines() if ln)  # one structured format


def test_third_party_warning_messages_and_extras_cannot_echo_untrusted_text() -> None:
    marker = "SYNTHETIC_WARNING_QUERY_CANARY"
    rec = logging.LogRecord(
        "opensearch.transport", logging.WARNING, __file__, 1, "failed: %s", (marker,), None
    )
    rec.backend_response = {"body": marker}  # type: ignore[attr-defined]
    out = json.loads(JsonFormatter().format(rec))
    assert out["logger"] == "opensearch.transport" and out["level"] == "WARNING"
    assert marker not in json.dumps(out) and "backend_response" not in out
