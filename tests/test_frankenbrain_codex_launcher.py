"""Behavioral tests for the safe Codex workspace launcher."""

from __future__ import annotations

import os
import stat
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="POSIX launcher requires bash and POSIX executable scripts; Windows uses bin/fbk.ps1",
)

LAUNCHER = Path(__file__).parents[1] / "bin" / "frankenbrain-codex"


def _make_core(root: Path) -> Path:
    core = root / "core"
    subprocess.run(["git", "init", "-q", str(core)], check=True, capture_output=True)
    return core


def _make_vault(root: Path) -> Path:
    vault = root / "vault"
    subprocess.run(["git", "init", "-q", str(vault)], check=True, capture_output=True)
    (vault / "00_System").mkdir()
    return vault


def _make_command(directory: Path, name: str, body: str) -> None:
    command = directory / name
    command.write_text("#!/usr/bin/env bash\nset -eu\n" + body, encoding="utf-8")
    command.chmod(command.stat().st_mode | stat.S_IXUSR)


def _run_launcher(
    tmp_path: Path, *args: str, gh_api_exit: int = 0
) -> subprocess.CompletedProcess[str]:
    commands = tmp_path / "commands"
    commands.mkdir()
    _make_command(commands, "getent", "exit 0\n")
    _make_command(
        commands, "gh", f'if [[ "$1" == "api" ]]; then exit {gh_api_exit}; fi\nexit 0\n'
    )
    _make_command(commands, "codex", 'printf "%s\\n" "$@"\n')
    environment = {
        **os.environ,
        "FRANKENBRAIN_CORE": str(_make_core(tmp_path)),
        "FRANKENBRAIN_VAULT": str(_make_vault(tmp_path)),
        "PATH": f"{commands}:{os.environ['PATH']}",
    }
    return subprocess.run(
        [str(LAUNCHER), *args],
        text=True,
        capture_output=True,
        env=environment,
        check=False,
    )


def test_check_mode_accepts_a_ready_workspace_without_starting_codex(
    tmp_path: Path,
) -> None:
    # Act
    result = _run_launcher(tmp_path, "--check")

    # Assert
    assert result.returncode == 0
    assert "local workspace checks passed" in result.stdout.lower()
    assert "github checks passed" in result.stdout.lower()
    assert "--cd" not in result.stdout


def test_launcher_starts_codex_from_the_validated_core(tmp_path: Path) -> None:
    # Arrange
    core = tmp_path / "core"

    # Act
    result = _run_launcher(tmp_path, "--model", "test-model")

    # Assert
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["--cd", str(core), "--model", "test-model"]


def test_launcher_stops_when_github_authentication_fails(tmp_path: Path) -> None:
    # Act
    result = _run_launcher(tmp_path, "--check", gh_api_exit=1)

    # Assert
    assert result.returncode != 0
    assert "GitHub authentication" in result.stderr


def test_launcher_stops_before_dns_when_the_vault_is_not_writable(
    tmp_path: Path,
) -> None:
    # Arrange
    vault = _make_vault(tmp_path)
    vault.chmod(0o555)
    commands = tmp_path / "commands"
    commands.mkdir()
    _make_command(commands, "getent", 'echo "DNS must not run" >&2\nexit 99\n')
    environment = {
        **os.environ,
        "FRANKENBRAIN_CORE": str(_make_core(tmp_path)),
        "FRANKENBRAIN_VAULT": str(vault),
        "PATH": f"{commands}:{os.environ['PATH']}",
    }

    # Act
    result = subprocess.run(
        [str(LAUNCHER), "--check"],
        text=True,
        capture_output=True,
        env=environment,
        check=False,
    )

    # Assert
    assert result.returncode != 0
    assert "not writable" in result.stderr
    assert "DNS must not run" not in result.stderr


def test_launcher_resolves_a_quoted_descriptor_path(tmp_path: Path) -> None:
    """T03: the launcher must resolve the vault through the same resolver as
    the commands. The old awk parser kept the YAML quotes, so a quoted path
    with spaces resolved to a path that does not exist."""
    core = _make_core(tmp_path)
    vault = _make_vault(tmp_path / "vault with spaces")
    descriptor = core / ".frankenbrain" / "frankenbrain-workspace.yaml"
    descriptor.parent.mkdir(parents=True)
    descriptor.write_text(
        f'repos:\n  vault:\n    local_path: "{vault}"\n', encoding="utf-8"
    )
    commands = tmp_path / "commands"
    commands.mkdir()
    _make_command(commands, "getent", "exit 0\n")
    _make_command(commands, "gh", "exit 0\n")
    _make_command(commands, "codex", 'printf "%s\\n" "$@"\n')
    environment = {
        **os.environ,
        "FRANKENBRAIN_CORE": str(core),
        "PATH": f"{commands}:{os.environ['PATH']}",
    }
    environment.pop("FRANKENBRAIN_VAULT", None)

    # Act
    result = subprocess.run(
        [str(LAUNCHER), "--model", "test-model"],
        text=True,
        capture_output=True,
        env=environment,
        check=False,
    )

    # Assert
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["--cd", str(core), "--model", "test-model"]
