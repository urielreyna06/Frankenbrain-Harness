import argparse
import datetime
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]


class VaultSnapshotError(Exception):
    pass


class GitNotFoundError(VaultSnapshotError):
    pass


@dataclass
class SnapshotResult:
    commit_hash: str | None
    files_changed: int
    is_new_repo: bool
    timestamp: str
    ignored_paths: int = 0


_GITIGNORE_DEFAULT = """\
.obsidian/
.claude/
.claudian/
Claude_Sessions/
.frankenbrain/
__pycache__/
*.pyc
.DS_Store
"""


# Plugin/tool state kept out of the first commit of a new repo. Only the
# initial ``git add -A`` excludes them; existing repos keep their behaviour.
_INITIAL_EXCLUDED_DIRS = (
    ".obsidian",
    ".copilot",
    ".opencode",
    ".claude",
    ".claudian",
    ".smart-env",
    "Claude_Sessions",
    ".frankenbrain",
)


_GIT_AUTHOR = {
    "GIT_AUTHOR_NAME": "Vault Snapshot",
    "GIT_AUTHOR_EMAIL": "vault@localhost",
    "GIT_COMMITTER_NAME": "Vault Snapshot",
    "GIT_COMMITTER_EMAIL": "vault@localhost",
}


def _run_git(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            cwd=cwd,
            check=True,
            env={**os.environ, **_GIT_AUTHOR},
        )
    except FileNotFoundError as e:
        raise GitNotFoundError("git binary not found in PATH") from e


def _ensure_gitignore(vault_root: Path) -> bool:
    """Create the default .gitignore if missing; return True when created."""
    gitignore_path = vault_root / ".gitignore"
    if gitignore_path.exists():
        return False
    gitignore_path.write_text(_GITIGNORE_DEFAULT)
    return True


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_ignored(repo_root: Path, rel: str) -> bool:
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--", rel],
        cwd=repo_root,
        capture_output=True,
        env={**os.environ, **_GIT_AUTHOR},
        check=False,
    )
    if result.returncode not in (0, 1):
        raise subprocess.CalledProcessError(
            result.returncode, result.args, stderr=result.stderr
        )
    return result.returncode == 0


def snapshot_vault(
    vault_root: Path,
    message: str | None = None,
    only_paths: list[Path] | None = None,
    include_untracked: bool = False,
) -> SnapshotResult:
    """Commit the vault.

    With ``only_paths=None`` only already-tracked changes are staged
    (``git add -u``), plus a ``.gitignore`` this call created itself. New
    untracked files stay out unless ``include_untracked`` is True (the old
    ``git add -A`` behaviour) or the repo is new, where nothing is tracked
    yet. With ``only_paths`` (D059) only those explicit paths, plus a
    ``.gitignore`` this call created itself, are staged; tracked changes
    the caller did not name stay out too (D040-C).
    """
    if not vault_root.exists():
        raise FileNotFoundError(f"vault_root not found: {vault_root}")

    try:
        next(vault_root.iterdir())
    except StopIteration:
        raise ValueError(f"vault_root is empty: {vault_root}")

    try:
        repo_root = Path(
            _run_git("rev-parse", "--show-toplevel", cwd=vault_root).stdout.strip()
        )
        is_new = False
    except subprocess.CalledProcessError:
        repo_root = vault_root
        is_new = True

    if is_new:
        _run_git("init", cwd=vault_root)

    created_gitignore = _ensure_gitignore(vault_root)
    pathspec = os.path.relpath(vault_root.resolve(), repo_root.resolve())
    scope = ("--", pathspec)

    if only_paths is None:
        if is_new:
            _run_git("add", "-A", *scope, cwd=repo_root)
            prefix = "" if pathspec == "." else f"{pathspec}/"
            for name in _INITIAL_EXCLUDED_DIRS:
                if (vault_root / name).exists():
                    _run_git(
                        "rm",
                        "--cached",
                        "-r",
                        "--quiet",
                        "--ignore-unmatch",
                        "--",
                        f"{prefix}{name}",
                        cwd=repo_root,
                    )
        elif include_untracked:
            _run_git("add", "-A", *scope, cwd=repo_root)
        else:
            _run_git("add", "-u", *scope, cwd=repo_root)
            if created_gitignore:
                _run_git(
                    "add",
                    "--",
                    os.path.relpath(
                        (vault_root / ".gitignore").resolve(), repo_root.resolve()
                    ),
                    cwd=repo_root,
                )
        commit_scope = scope
    else:
        commit_targets: list[str] = []
        ignored_paths = 0
        explicit = [Path(p).resolve() for p in only_paths]
        if created_gitignore:
            explicit.append((vault_root / ".gitignore").resolve())
        for path in explicit:
            if path.exists():
                rel = os.path.relpath(path, repo_root.resolve())
                if _is_ignored(repo_root, rel):
                    ignored_paths += 1
                    continue
                _run_git("add", "--", rel, cwd=repo_root)
                if rel not in commit_targets:
                    commit_targets.append(rel)
        if not commit_targets:
            try:
                hash_out = _run_git("rev-parse", "HEAD", cwd=repo_root)
                current_hash = hash_out.stdout.strip()
            except subprocess.CalledProcessError:
                current_hash = None
            return SnapshotResult(
                commit_hash=current_hash,
                files_changed=0,
                is_new_repo=is_new,
                timestamp=_now_iso(),
                ignored_paths=ignored_paths,
            )
        commit_scope = ("--", *commit_targets)

    staged = _run_git("diff", "--name-only", "--cached", *commit_scope, cwd=repo_root)
    if not staged.stdout.strip():
        try:
            hash_out = _run_git("rev-parse", "HEAD", cwd=repo_root)
            current_hash = hash_out.stdout.strip()
        except subprocess.CalledProcessError:
            current_hash = None
        return SnapshotResult(
            commit_hash=current_hash,
            files_changed=0,
            is_new_repo=is_new,
            timestamp=_now_iso(),
            ignored_paths=ignored_paths if only_paths is not None else 0,
        )

    diff_out = _run_git("diff", "--name-only", "--cached", *commit_scope, cwd=repo_root)
    files = len(diff_out.stdout.strip().splitlines()) if diff_out.stdout.strip() else 0

    msg = message or f"vault snapshot {_now_iso()}"
    commit_cmd = ["commit", "-m", msg]
    if only_paths is not None and not is_new:
        commit_cmd.append("--only")
    _run_git(*commit_cmd, *commit_scope, cwd=repo_root)

    hash_out = _run_git("rev-parse", "HEAD", cwd=repo_root)
    commit_hash = hash_out.stdout.strip()

    return SnapshotResult(
        commit_hash=commit_hash,
        files_changed=files,
        is_new_repo=is_new,
        timestamp=_now_iso(),
        ignored_paths=ignored_paths if only_paths is not None else 0,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Commit vault content in its containing Git repository."
    )
    parser.add_argument(
        "--message",
        default=None,
        help="Commit message (default: 'vault snapshot <UTC timestamp>').",
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    parser.add_argument(
        "--include-untracked",
        action="store_true",
        help="Also commit new untracked files (old git add -A behaviour). "
        "Default: only already-tracked changes are committed.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    """CLI for step 3 of closing a session: commit the memory layer.

    This existed as documentation before it existed as code. The skill
    ``using-vault-bridges`` listed ``vault_git_snapshot [--message "msg"]`` and
    named it step 3 of the close workflow, but the module had no entry point --
    so ``python -m src.vault_git_snapshot`` ran, committed nothing, and exited
    0. Sessions closed "successfully" while leaving the vault dirty; that is how
    a U-SR-01 session-pack update sat uncommitted from 2026-08-07 unnoticed.

    Hence the two properties the tests pin: it always prints what it did, and a
    missing vault exits non-zero. Silence plus a success code was the bug.
    """
    args = _build_parser().parse_args(argv)
    try:
        result = snapshot_vault(
            resolve_vault_arg(args.vault),
            args.message,
            include_untracked=args.include_untracked,
        )
    except (FileNotFoundError, VaultSnapshotError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)

    if result.files_changed == 0:
        print(f"Nothing to commit; vault already clean at {result.commit_hash}")
        return
    scope = " (new repo)" if result.is_new_repo else ""
    print(
        f"Snapshot {result.commit_hash}{scope}: "
        f"{result.files_changed} file(s) at {result.timestamp}"
    )


if __name__ == "__main__":
    main()
