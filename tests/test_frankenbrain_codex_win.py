"""Native Windows Codex preflight launcher checks."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows launcher")
LAUNCHER = Path(__file__).parents[1] / "bin" / "frankenbrain-codex.ps1"


def run_launcher(*args, core=None, vault=None):
    env = os.environ.copy()
    if core is not None:
        env["FRANKENBRAIN_CORE"] = str(core)
    if vault is not None:
        env["FRANKENBRAIN_VAULT"] = str(vault)
    env["FRANKENBRAIN_PYTHON"] = sys.executable
    return subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(LAUNCHER),
            *args,
        ],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )


def test_help_exits_without_preflight(tmp_path):
    result = run_launcher("--help", core=tmp_path / "missing")
    assert result.returncode == 0
    assert "Usage: frankenbrain-codex" in result.stdout


def test_check_rejects_extra_codex_arguments(tmp_path):
    result = run_launcher("--check", "--sandbox", core=tmp_path / "missing")
    assert result.returncode != 0
    assert "--check does not accept Codex arguments" in result.stderr


def test_check_reports_missing_core(tmp_path):
    result = run_launcher("--check", core=tmp_path / "missing")
    assert result.returncode != 0
    assert "core directory does not exist" in result.stderr


def test_check_reports_missing_vault(tmp_path):
    result = run_launcher("--check", core=tmp_path, vault=tmp_path / "missing")
    assert result.returncode != 0
    assert "vault directory does not exist" in result.stderr


def test_check_reports_non_git_core(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (tmp_path / ".git").write_text("gitdir: missing\n", encoding="utf-8")
    result = run_launcher("--check", core=tmp_path, vault=vault)
    assert result.returncode != 0
    assert "core is not a Git worktree" in result.stderr
