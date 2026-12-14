"""Tests for src/worker_verify.py (independent check of worker_done claims)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src.worker_verify import main, verify_worker_done

OK = [sys.executable, "-c", "raise SystemExit(0)"]
FAIL = [sys.executable, "-c", "raise SystemExit(3)"]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "work")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    _git(tmp_path, "add", "a.txt")
    _git(tmp_path, "commit", "-q", "-m", "init")
    return tmp_path


def test_accepts_when_branch_commit_and_verify_hold(repo: Path) -> None:
    sha = _git(repo, "rev-parse", "HEAD")
    assert verify_worker_done(str(repo), "work", sha, OK).accepted
    assert verify_worker_done(str(repo), "work", sha[:7], OK).accepted


def test_rejects_missing_branch(repo: Path) -> None:
    verdict = verify_worker_done(str(repo), "nope", "abc1234", OK)
    assert not verdict.accepted
    assert "branch_missing" in verdict.reasons


def test_rejects_commit_mismatch(repo: Path) -> None:
    verdict = verify_worker_done(str(repo), "work", "deadbee", OK)
    assert verdict.reasons == ("commit_mismatch",)


def test_rejects_failing_verify_command(repo: Path) -> None:
    sha = _git(repo, "rev-parse", "HEAD")
    verdict = verify_worker_done(str(repo), "work", sha, FAIL)
    assert verdict.reasons == ("verify_failed: exit 3",)


def test_rejects_empty_verify_command(repo: Path) -> None:
    sha = _git(repo, "rev-parse", "HEAD")
    assert (
        "verify_command_missing"
        in verify_worker_done(str(repo), "work", sha, []).reasons
    )


def test_cli_exit_codes(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sha = _git(repo, "rev-parse", "HEAD")
    base = ["--repo", str(repo), "--branch", "work", "--commit", sha, "--"]
    assert main(base + OK) == 0
    assert main(base + FAIL) == 1
    assert '"accepted": false' in capsys.readouterr().out
