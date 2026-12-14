import os
import subprocess
from pathlib import Path

import pytest

from src.vault_git_snapshot import (
    GitNotFoundError,
    SnapshotResult,
    _GITIGNORE_DEFAULT,
    snapshot_vault,
)


def _populate_vault(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        },
    )
    return result.stdout.strip()


def _monorepo(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "core"
    vault = root / "vault"
    _populate_vault(vault, {".gitignore": ".frankenbrain/\n", "note.md": "v1\n"})
    (root / "README.md").write_text("core v1\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "base")
    return root, vault


class TestSnapshotVault:
    def test_embedded_vault_commits_only_vault_and_preserves_staged_core(
        self, tmp_path: Path
    ) -> None:
        root, vault = _monorepo(tmp_path)
        (root / "README.md").write_text("core v2\n", encoding="utf-8")
        _git(root, "add", "README.md")
        (vault / "new.md").write_text("new note\n", encoding="utf-8")

        result = snapshot_vault(vault, message="vault only")

        assert result.is_new_repo is False
        assert result.files_changed == 1
        assert not (vault / ".git").exists()
        assert _git(root, "log", "-1", "--format=%s") == "vault only"
        assert (
            _git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD")
            == "vault/new.md"
        )
        assert _git(root, "diff", "--cached", "--name-only") == "README.md"

    def test_only_paths_excludes_other_untracked_files(self, tmp_path: Path) -> None:
        root, vault = _monorepo(tmp_path)
        (vault / "note.md").write_text("v2\n", encoding="utf-8")
        (vault / "written.md").write_text("w\n", encoding="utf-8")
        (vault / "stray.md").write_text("stray\n", encoding="utf-8")

        result = snapshot_vault(vault, only_paths=[vault / "written.md"])

        assert result.files_changed == 2
        committed = _git(
            root, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"
        )
        assert sorted(committed.splitlines()) == ["vault/note.md", "vault/written.md"]
        assert _git(root, "status", "--porcelain", "--", "vault") == "?? vault/stray.md"

    def test_only_paths_with_only_untracked_leaves_nothing_to_commit(
        self, tmp_path: Path
    ) -> None:
        root, vault = _monorepo(tmp_path)
        head = _git(root, "rev-parse", "HEAD")
        (vault / "stray.md").write_text("stray\n", encoding="utf-8")

        result = snapshot_vault(vault, only_paths=[])

        assert result.files_changed == 0
        assert result.commit_hash == head

    def test_embedded_vault_ignores_only_core_changes(self, tmp_path: Path) -> None:
        root, vault = _monorepo(tmp_path)
        original_head = _git(root, "rev-parse", "HEAD")
        (root / "README.md").write_text("core v2\n", encoding="utf-8")
        _git(root, "add", "README.md")

        result = snapshot_vault(vault)

        assert result.files_changed == 0
        assert result.commit_hash == original_head
        assert _git(root, "diff", "--cached", "--name-only") == "README.md"

    def test_first_snapshot_new_repo(self, tmp_path: Path) -> None:
        _populate_vault(tmp_path, {"test.md": "# Hello"})
        result = snapshot_vault(tmp_path)
        assert isinstance(result, SnapshotResult)
        assert result.commit_hash is not None
        assert len(result.commit_hash) == 40
        assert result.files_changed > 0
        assert result.is_new_repo is True
        assert (tmp_path / ".git").exists()

    def test_snapshot_no_changes_idempotent(self, tmp_path: Path) -> None:
        _populate_vault(tmp_path, {"test.md": "# Hello"})
        snapshot_vault(tmp_path)
        result = snapshot_vault(tmp_path)
        assert result.commit_hash is not None
        assert result.files_changed == 0

    def test_custom_commit_message(self, tmp_path: Path) -> None:
        _populate_vault(tmp_path, {"test.md": "# Hello"})
        snapshot_vault(tmp_path, message="my custom message")
        log = (tmp_path / ".git").parent  # git log runs from repo root — tmp_path
        proc = __import__("subprocess").run(
            ["git", "log", "--format=%s", "-1"],
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )
        assert proc.stdout.strip() == "my custom message"

    def test_vault_root_not_found(self) -> None:
        with pytest.raises(FileNotFoundError, match="vault_root not found"):
            snapshot_vault(Path("/nonexistent/vault"))

    def test_empty_vault_root_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="vault_root is empty"):
            snapshot_vault(tmp_path)

    def test_gitignore_created_with_defaults(self, tmp_path: Path) -> None:
        _populate_vault(tmp_path, {"test.md": "# Hello"})
        snapshot_vault(tmp_path)
        gitignore = tmp_path / ".gitignore"
        assert gitignore.exists()
        content = gitignore.read_text(encoding="utf-8")
        for entry in _GITIGNORE_DEFAULT.strip().splitlines():
            assert entry in content

    def test_existing_gitignore_not_overwritten(self, tmp_path: Path) -> None:
        _populate_vault(tmp_path, {"test.md": "# Hello"})
        custom = "# custom\n*.log\n"
        (tmp_path / ".gitignore").write_text(custom, encoding="utf-8")
        snapshot_vault(tmp_path)
        assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == custom

    def test_git_not_available(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _populate_vault(tmp_path, {"test.md": "# Hello"})
        monkeypatch.setenv("PATH", "")
        with pytest.raises(GitNotFoundError, match="git binary not found"):
            snapshot_vault(tmp_path)

    def test_uses_tmp_path_only(self, tmp_path: Path) -> None:
        _populate_vault(tmp_path, {"test.md": "# Hello"})
        snapshot_vault(tmp_path)
        for entry in tmp_path.parent.parent.iterdir():
            if entry.resolve() == tmp_path.parent.resolve():
                continue
            assert not (entry / ".git").exists()


def test_snapshot_only_paths_does_not_commit_prestaged_untracked_file(tmp_path: Path):
    """High #3 (review 2026-12-05): only_paths must not commit unrelated pre-staged files."""
    from src.vault_git_snapshot import snapshot_vault

    vault = tmp_path / "vault"
    vault.mkdir()
    note_a = vault / "a.md"
    note_a.write_text("initial\n", encoding="utf-8")
    snapshot_vault(vault, message="init")

    unrelated = vault / "unrelated.md"
    unrelated.write_text("do not commit\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "--", "unrelated.md"],
        cwd=vault,
        check=True,
        capture_output=True,
    )

    target = vault / "target.md"
    target.write_text("commit only me\n", encoding="utf-8")
    res = snapshot_vault(vault, message="only target", only_paths=[target])
    assert res.files_changed == 1

    committed = subprocess.run(
        ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
        cwd=vault,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert "target.md" in committed
    assert "unrelated.md" not in committed
