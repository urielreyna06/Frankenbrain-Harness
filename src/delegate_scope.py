"""B21 delegation scope gate: validate cwd/repo against an allowlist before any CLI call.

This is a cwd/repo gate, NOT a filesystem sandbox: it only checks where the
CLI is launched. The spawned CLI can still read or write anywhere its own
permissions allow; confinement must come from the CLI's own sandboxing.

Policy: every path is resolved (symlinks followed) before comparison. A repo
that is itself a symlink to an allowed repo is allowed, because the resolved
target is what the CLI would touch. A cwd that lexically sits inside the repo
but resolves outside it is a ``symlink_escape``.

Linked git worktrees: a repo that is not itself allowlisted is still accepted
when it is a linked worktree of an allowlisted repo. That requires, via pure
file reads (no subprocess): ``<repo>/.git`` is a file holding
``gitdir: <main>/.git/worktrees/<name>``; ``<main>`` (resolved) is in the
allowlist; and ``<main>/.git/worktrees/<name>/gitdir`` exists and resolves to
``<repo>/.git``. Any mismatch (forged ``.git`` file, back-pointer to another
path, non-allowlisted main) is ``repo_not_allowed``.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any


class ScopeError(ValueError):
    """Scope refusal; ``reason`` is one of the stable codes below."""

    REASONS = ("cwd_missing", "cwd_outside_repo", "repo_not_allowed", "symlink_escape")

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def _resolve(path: str | os.PathLike[str]) -> Path | None:
    try:
        return Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        return None


_GITDIR_PREFIX = "gitdir:"


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def _is_linked_worktree_of(repo: Path, allowed: set[Path]) -> bool:
    """True if ``repo`` is a verified linked worktree of an allowlisted repo."""
    dot_git = repo / ".git"
    if dot_git.is_symlink() or not dot_git.is_file():
        return False
    pointer = _read_text(dot_git)
    if pointer is None or not pointer.startswith(_GITDIR_PREFIX):
        return False
    admin = _resolve(repo / pointer[len(_GITDIR_PREFIX) :].strip())
    if admin is None or admin.parent.name != "worktrees":
        return False
    git_dir = admin.parent.parent
    if git_dir.name != ".git" or git_dir.parent not in allowed:
        return False
    back = _read_text(admin / "gitdir")
    if back is None:
        return False
    return _resolve(admin / back.strip()) == dot_git.resolve()


def check_scope(
    cwd: str | os.PathLike[str],
    repo: str | os.PathLike[str],
    allowlist: Iterable[str | os.PathLike[str]],
) -> tuple[Path, Path]:
    """Return resolved ``(cwd, repo)`` or raise :class:`ScopeError`."""
    real_cwd = _resolve(cwd)
    if real_cwd is None or not real_cwd.is_dir():
        raise ScopeError("cwd_missing", str(cwd))
    real_repo = _resolve(repo)
    allowed = {p for p in (_resolve(a) for a in allowlist) if p is not None}
    if real_repo is None or not (
        real_repo in allowed or _is_linked_worktree_of(real_repo, allowed)
    ):
        raise ScopeError("repo_not_allowed", str(repo))
    if not real_cwd.is_relative_to(real_repo):
        lexical_cwd = Path(os.path.abspath(cwd))
        lexical_repo = Path(os.path.abspath(repo))
        if lexical_cwd.is_relative_to(lexical_repo):
            raise ScopeError("symlink_escape", str(cwd))
        raise ScopeError("cwd_outside_repo", str(cwd))
    return real_cwd, real_repo


def guarded_run(
    run: Callable[..., Any],
    command: Any,
    *,
    cwd: str | os.PathLike[str],
    repo: str | os.PathLike[str],
    allowlist: Iterable[str | os.PathLike[str]],
    **kwargs: Any,
) -> Any:
    """Call ``run`` only after the scope check passes; never on refusal."""
    real_cwd, _ = check_scope(cwd, repo, allowlist)
    return run(command, cwd=str(real_cwd), **kwargs)
