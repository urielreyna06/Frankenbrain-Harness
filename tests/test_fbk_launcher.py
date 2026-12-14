"""Behavioral tests for bin/fbk -- run a bridge from any working directory."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="POSIX launcher requires bash and POSIX executable scripts; Windows uses bin/fbk.ps1",
)

CORE = Path(__file__).parents[1]
LAUNCHER = CORE / "bin" / "fbk"


def _make_vault(root: Path) -> Path:
    (root / "00_System").mkdir(parents=True)
    return root


def _run(cwd: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, **env}
    environment.pop("FRANKENBRAIN_CORE", None)
    # CI has no <core>/.venv; run the bridge with the interpreter running pytest.
    environment.setdefault("FRANKENBRAIN_PYTHON", sys.executable)
    return subprocess.run(
        ["bash", str(LAUNCHER), *args],
        cwd=cwd,
        env=environment,
        text=True,
        capture_output=True,
        timeout=60,
    )


def test_help_exits_zero_and_shows_usage(tmp_path):
    result = _run(tmp_path, "--help")

    assert result.returncode == 0
    assert "Usage: fbk" in result.stdout


def test_root_prints_the_core_repository(tmp_path):
    result = _run(tmp_path, "root")

    assert result.returncode == 0
    assert Path(result.stdout.strip()) == CORE


def test_runs_a_bridge_from_a_foreign_directory(tmp_path):
    vault = _make_vault(tmp_path / "vault")

    result = _run(tmp_path, "vault_resolve", "--print", VAULT_ROOT=str(vault))

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(vault)


def test_a_local_src_package_does_not_shadow_the_core(tmp_path):
    # Arrange: the caller's project has its own src/ with the same module name.
    shadow = tmp_path / "src"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("", encoding="utf-8")
    (shadow / "vault_resolve.py").write_text('print("SHADOW")\n', encoding="utf-8")
    vault = _make_vault(tmp_path / "vault")

    # Act
    result = _run(tmp_path, "vault_resolve", "--print", VAULT_ROOT=str(vault))

    # Assert
    assert "SHADOW" not in result.stdout
    assert result.stdout.strip() == str(vault)


def test_invalid_bridge_name_is_rejected(tmp_path):
    result = _run(tmp_path, "../etc/passwd")

    assert result.returncode == 2
    assert "invalid bridge name" in result.stderr


def test_unknown_bridge_is_rejected(tmp_path):
    result = _run(tmp_path, "no_such_bridge")

    assert result.returncode == 2
    assert "unknown bridge: no_such_bridge" in result.stderr


def test_missing_python_is_reported(tmp_path):
    result = _run(
        tmp_path,
        "vault_resolve",
        "--print",
        FRANKENBRAIN_PYTHON=str(tmp_path / "missing-python"),
    )

    assert result.returncode == 2
    assert "python not found" in result.stderr
