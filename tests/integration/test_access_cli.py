"""Operator CLI for sessions, groups and the sandbox: tokens are shown once and never persisted,
logged, listed or written world-readable. Runs ``cli.main`` against the dedicated test database."""

from __future__ import annotations

import json
import logging
import stat
from pathlib import Path

import pytest

from contextforge import cli
from contextforge.access.authority import AccessAuthority
from contextforge.access.tokens import hash_token, well_formed
from contextforge.db.store import RecordStore

ACME = "acme-eng"


@pytest.fixture
def cli_env(
    monkeypatch: pytest.MonkeyPatch, pg_dsn: str, store: RecordStore, world: AccessAuthority
) -> None:
    monkeypatch.setenv("CONTEXTFORGE_DATABASE_URL", pg_dsn)


def test_issue_prints_only_the_token_on_stdout_and_stores_only_its_hash(
    cli_env: None,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    store: RecordStore,
) -> None:
    with caplog.at_level(logging.DEBUG):
        assert (
            cli.main(["session", "issue", "--tenant", ACME, "--principal", "alice", "--ttl", "600"])
            == 0
        )
    out, err = capsys.readouterr()
    token = out.strip()
    assert well_formed(token) and "\n" not in token  # stdout is exactly the token
    assert token not in err and token not in caplog.text  # never in diagnostics or logs
    meta = json.loads(err.strip().splitlines()[-1])
    assert set(meta) == {"session_id", "expires_at", "token_written_to"}
    rows = repr(store.conn.execute("SELECT * FROM sessions").fetchall())
    assert token not in rows and hash_token(token) in rows
    assert cli.main(["session", "list"]) == 0
    listing = capsys.readouterr().out
    assert token not in listing and hash_token(token) not in listing and "token_hash" not in listing


def test_token_file_is_private_and_never_overwritten(
    cli_env: None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "alice.token"
    args = ["session", "issue", "--tenant", ACME, "--principal", "alice", "--token-file", str(f)]
    assert cli.main(args) == 0
    token = f.read_text().strip()
    assert well_formed(token) and token not in capsys.readouterr().out
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert cli.main(args) == 1  # refuses to overwrite (exclusive create)
    assert f.read_text().strip() == token


def test_ttl_is_clamped_to_the_configured_maximum(
    cli_env: None, capsys: pytest.CaptureFixture[str], store: RecordStore
) -> None:
    assert (
        cli.main(["session", "issue", "--tenant", ACME, "--principal", "bob", "--ttl", "86400"])
        == 0
    )
    capsys.readouterr()
    row = store.conn.execute(
        "SELECT expires_at - issued_at AS ttl FROM sessions ORDER BY issued_at DESC LIMIT 1"
    ).fetchone()
    assert row is not None and row["ttl"].total_seconds() <= 8 * 3600  # sandbox_session_max_ttl_s


def test_bad_requests_are_refused_with_a_message_and_no_session(
    cli_env: None, capsys: pytest.CaptureFixture[str], store: RecordStore
) -> None:
    assert (
        cli.main(["session", "issue", "--tenant", ACME, "--principal", "erin"]) == 2
    )  # other tenant
    assert (
        cli.main(["session", "issue", "--tenant", ACME, "--principal", "alice", "--ttl", "5"]) == 2
    )
    assert "refused" in capsys.readouterr().err
    n = store.conn.execute("SELECT count(*) AS n FROM sessions").fetchone()
    assert n is not None and n["n"] == 0


def test_membership_commands_and_revocation(
    cli_env: None, capsys: pytest.CaptureFixture[str], store: RecordStore, world: AccessAuthority
) -> None:
    assert (
        cli.main(
            [
                "access",
                "member-remove",
                "--tenant",
                ACME,
                "--group",
                "finance",
                "--principal",
                "carol",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"changed": True}
    assert (
        cli.main(
            [
                "access",
                "member-remove",
                "--tenant",
                ACME,
                "--group",
                "finance",
                "--principal",
                "carol",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"changed": False}
    tok = world.issue_session(ACME, "carol", 600).token
    assert cli.main(["session", "revoke-principal", "--tenant", ACME, "--principal", "carol"]) == 0
    assert json.loads(capsys.readouterr().out) == {"revoked": 1}
    assert world.resolve_token(hash_token(tok)) is None


def test_sandbox_commands_are_idempotent_and_only_touch_sandbox_corpora(
    cli_env: None, capsys: pytest.CaptureFixture[str], store: RecordStore
) -> None:
    assert cli.main(["sandbox", "seed"]) == 0
    seeded = json.loads(capsys.readouterr().out)
    assert seeded["synthetic"] is True and seeded["seeded"] == {"duplicate": 12}
    assert cli.main(["sandbox", "status"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert {r["corpus_id"] for r in st["sandbox_corpora"]} == {ACME, "globex-sec"}
    assert cli.main(["sandbox", "matrix"]) == 0
    m = json.loads(capsys.readouterr().out)
    assert "incident/2026-04-cache-outage" in m["tenants"][ACME]["principals"]["alice"]["can_read"]
    assert (
        "incident/2026-04-cache-outage" in m["tenants"][ACME]["principals"]["dana"]["cannot_read"]
    )
    n = store.conn.execute("SELECT count(*) AS n FROM records WHERE corpus_id='public'").fetchone()
    assert n is not None and n["n"] == 0  # nothing was written to the public corpus
    assert cli.main(["sandbox", "scenario", "group-removal", "apply"]) == 0
    capsys.readouterr()
    assert cli.main(["sandbox", "scenario", "group-removal", "recover"]) == 0


def test_context_command_refuses_a_missing_or_malformed_token_and_never_takes_it_as_an_argument(
    cli_env: None, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CONTEXTFORGE_DEMO_TOKEN", raising=False)
    assert cli.main(["context", "x", "--scope", "sandbox"]) == 2
    assert "never pass it as an argument" in capsys.readouterr().err
    with pytest.raises(SystemExit):  # there is no --token option at all
        cli.main(["context", "x", "--scope", "sandbox", "--token", "cfs_x"])
