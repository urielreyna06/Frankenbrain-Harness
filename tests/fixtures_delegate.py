"""Fakes for B21 delegation tests: a scripted CLI ``run=`` and external git repos.

Nothing here calls a real CLI or the network. ``FakeRun`` replaces
``subprocess.run`` and answers according to a fixed mode.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

MODES = ("ok", "429", "trust_denied", "timeout", "malformed_json", "nonzero")

_GIT_IDENTITY = ("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid")


class FakeRun:
    """Callable ``run=`` stand-in that records calls and their ``cwd``."""

    def __init__(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown fake mode: {mode}")
        self.mode = mode
        self.calls = 0
        self.cwds: list[str | None] = []

    def __call__(self, command, **kwargs) -> subprocess.CompletedProcess:
        self.calls += 1
        self.cwds.append(kwargs.get("cwd"))
        if self.mode == "timeout":
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout") or 0)
        if self.mode == "429":
            return subprocess.CompletedProcess(
                command, 1, "", "Error: 429 rate_limit_error"
            )
        if self.mode == "trust_denied":
            return subprocess.CompletedProcess(
                command, 1, "", "Error: workspace trust required"
            )
        if self.mode == "malformed_json":
            return subprocess.CompletedProcess(command, 0, "{not json", "")
        if self.mode == "nonzero":
            return subprocess.CompletedProcess(command, 1, "", "boom")
        return subprocess.CompletedProcess(command, 0, '{"result":"ok"}', "")


def make_fake_run(mode: str) -> FakeRun:
    """Return a fake ``run=`` callable answering in ``mode``."""
    return FakeRun(mode)


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *_GIT_IDENTITY, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / "README.md").write_text(f"# {repo.name}\n", encoding="utf-8")
    (repo / "src.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def make_repos(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Create three committed git repos under ``tmp_path``.

    Returns ``(repo_a, repo_b, external)``. Each starts with a clean status.
    """
    return tuple(
        _init_repo(tmp_path / name) for name in ("repo_a", "repo_b", "external")
    )


def tree_hash(repo: Path) -> str:
    """Stable digest of every file in ``repo`` (paths and bytes), excluding ``.git``."""
    digest = hashlib.sha256()
    files = sorted(
        p
        for p in repo.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(repo).parts
    )
    for path in files:
        digest.update(path.relative_to(repo).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def porcelain(repo: Path) -> str:
    """``git status --porcelain`` output for ``repo`` (empty when clean)."""
    return _git(repo, "status", "--porcelain")
