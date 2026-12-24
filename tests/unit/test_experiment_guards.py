"""The experiment tooling must be unable to act on the development stack or unrelated containers.

These run the real shell/Python guards as subprocesses; none of them reaches Docker for a
container that is not already refused by name.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
EXP = str(ROOT / "scripts/exp.sh")


def run(*cmd: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(cmd),
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
        timeout=60,
        check=False,
    )


@pytest.mark.parametrize(
    "name",
    [
        "contextforge-opensearch-1",
        "contextforge-postgres-1",
        "escalyn-worker-1",
        "cfx-os4",
        "cfx-os1; rm -rf /",
        "",
        "../cfx-os1",
    ],
)
def test_only_allowlisted_experiment_containers_can_be_stopped_or_started(name: str) -> None:
    for action in ("stop", "start"):
        r = run(EXP, "node", action, name)
        assert r.returncode == 2 and "refused" in r.stderr + r.stdout


@pytest.mark.parametrize("var", ["COMPOSE_PROJECT_NAME", "COMPOSE_FILE", "COMPOSE_PROFILES"])
def test_a_compose_override_in_the_environment_is_refused(var: str) -> None:
    r = run(EXP, "status", env={var: "contextforge"})
    assert r.returncode == 2 and "refused" in r.stderr


def test_destroy_needs_an_explicit_flag_and_unknown_commands_do_nothing() -> None:
    assert run(EXP, "destroy").returncode == 2
    assert "pass --yes" in run(EXP, "destroy").stderr
    assert run(EXP, "up", "bogus").returncode == 2
    assert run(EXP, "frobnicate").returncode == 2


def test_the_script_only_ever_references_its_own_compose_project() -> None:
    text = Path(EXP).read_text()
    assert "PROJECT=cfx6" in text and "FILE=ops/profiles/phase6/compose.yaml" in text
    assert text.count("docker compose") == 1  # a single wrapper (`dc`) that pins -p and -f
    assert '-p "$PROJECT" -f "$FILE"' in text
    compose = (ROOT / "ops/profiles/phase6/compose.yaml").read_text()
    for forbidden in (
        "127.0.0.1:15432",
        "127.0.0.1:9200:",
        "contextforge-postgres",
        "contextforge-opensearch",
        "external: true",
    ):
        assert forbidden not in compose, forbidden
    # every published port is loopback-only and in the experiment range
    ports = [
        ln.strip()
        for ln in compose.splitlines()
        if "127.0.0.1:" in ln and ":" in ln and "ports" in ln
    ]
    assert ports and all('"127.0.0.1:2' in p for p in ports), ports


@pytest.mark.parametrize(
    "script", ["phase6_measure.py", "phase6_fault.py", "phase6_restore.py", "phase6_raw_engine.py"]
)
def test_experiment_drivers_refuse_env_files_outside_the_experiment_profile_directory(
    script: str,
) -> None:
    py = str(ROOT / ".venv/bin/python") if (ROOT / ".venv/bin/python").exists() else sys.executable
    args = [py, f"scripts/{script}", "--env", ".env", "--label", "x"]
    if script == "phase6_fault.py":
        args += ["--scenario", "node"]
    r = run(*args)
    assert r.returncode == 2 and "refused" in r.stdout + r.stderr
