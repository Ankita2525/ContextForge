import json
from pathlib import Path

import httpx
import pytest

from contextforge.cli import build_parser, main


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)  # no stray .env
    for k in ("CONTEXTFORGE_DATABASE_URL", "CONTEXTFORGE_GITHUB_TOKEN"):
        monkeypatch.delenv(k, raising=False)


def test_live_ingest_requires_explicit_flag_and_never_touches_network(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_network(*a: object, **k: object) -> None:
        raise AssertionError("network used without --live")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    assert main(["ingest", "github-issues"]) == 2
    assert "--live" in capsys.readouterr().err


def test_ingest_rejects_non_allowlisted_repo_before_any_network_or_db(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CONTEXTFORGE_DATABASE_URL", "postgresql://u:pw-not-real@127.0.0.1:1/x")
    assert main(["ingest", "github-issues", "--live", "--repo", "torvalds/linux"]) == 2
    assert "not allowlisted" in capsys.readouterr().err


def test_config_check_masks_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(
        "CONTEXTFORGE_DATABASE_URL", "postgresql://u:very-secret-pw@127.0.0.1:5432/db"
    )
    monkeypatch.setenv("CONTEXTFORGE_GITHUB_TOKEN", "ghp_" + "c" * 36)
    assert main(["config", "check"]) == 0
    out = capsys.readouterr().out
    assert "very-secret-pw" not in out and "ghp_" not in out
    assert json.loads(out)["github_token"] == "<set>"


def test_invalid_config_exits_2_without_echoing_secret(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CONTEXTFORGE_DATABASE_URL", "mysql://u:leaky-secret@h/db")
    assert main(["config", "check"]) == 2
    assert "leaky-secret" not in capsys.readouterr().err


def test_db_commands_need_a_database_url(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["db", "migrate"]) == 2
    assert "DATABASE_URL" in capsys.readouterr().err


def test_rollback_is_refused_before_any_connection_without_yes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CONTEXTFORGE_DATABASE_URL", "postgresql://u:pw-not-real@127.0.0.1:1/x")

    def no_connect(*a: object, **k: object) -> None:
        raise AssertionError("connected before confirmation")

    monkeypatch.setattr("contextforge.db.store.connect", no_connect)
    assert main(["db", "rollback"]) == 2
    assert "--yes" in capsys.readouterr().err


def test_every_command_is_parseable() -> None:
    p = build_parser()
    for argv in (
        ["config", "check"], ["db", "migrate"], ["index", "create"], ["index", "check"],
        ["index", "sync"], ["ingest", "github-issues", "--live"], ["status"],
        ["search", "q"], ["serve"],
    ):  # fmt: skip
        p.parse_args(argv)
