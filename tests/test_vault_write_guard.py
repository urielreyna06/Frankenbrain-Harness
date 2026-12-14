"""U-WRITE-02: the Phase 0.1 write guard applies to every note, not one file.

B13 protected exactly one path -- ``00_System/session-pack.md``. Every other
note (checkpoints, specs, new notes) was written with no HEAD comparison, no
local-change check and no atomic replace. This unit moves the guard down into
the single writer U-WRITE-01 created, so every caller inherits it and nobody
has to remember to ask for it.

Two decisions are pinned here because they are the ones that would silently
break things:

- **Untracked is not dirty.** ``git status --porcelain -- <new note>`` prints
  ``?? path``. Reading that as "uncommitted changes" would block the creation
  of every new note. Tracked means it is in the audit trail; untracked means it
  is still a draft.
- **Atomic writing must not change file permissions.** ``mkstemp`` creates
  0600 while ``write_text`` yields 0644, so generalising the atomic write
  without care would quietly make the whole vault owner-only.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src._vault import VaultMovedError, write_note_file

NOTE = "10_Specs/n.md"


def _git(vault: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(vault), *args], check=True, capture_output=True, text=True
    )


def _git_vault(tmp_path: Path) -> Path:
    """A vault that is a git repo with one committed note."""
    vault = tmp_path / "vault"
    (vault / "10_Specs").mkdir(parents=True)
    (vault / NOTE).write_text("first\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(vault)], check=True, capture_output=True)
    _git(vault, "config", "user.email", "t@t")
    _git(vault, "config", "user.name", "t")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "initial")
    return vault


def _head(vault: Path) -> str:
    return _git(vault, "rev-parse", "HEAD").stdout.strip()


def _commit_elsewhere(vault: Path) -> None:
    """A concurrent session commits something between read and write."""
    (vault / "10_Specs" / "other.md").write_text("other\n", encoding="utf-8")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "concurrent")


class TestExpectHeadMatching:
    def test_current_head_allows_the_write(self, tmp_path: Path) -> None:
        vault = _git_vault(tmp_path)

        write_note_file(vault, NOTE, "second\n", force=True, expect_head=_head(vault))

        assert (vault / NOTE).read_text(encoding="utf-8") == "second\n"


class TestExpectHeadStale:
    def test_stale_head_is_refused_before_writing(self, tmp_path: Path) -> None:
        vault = _git_vault(tmp_path)
        observed = _head(vault)
        _commit_elsewhere(vault)

        with pytest.raises(VaultMovedError) as exc:
            write_note_file(vault, NOTE, "second\n", force=True, expect_head=observed)

        assert exc.value.reason == "stale_vault_revision"
        assert exc.value.retryable is True
        assert (vault / NOTE).read_text(encoding="utf-8") == "first\n"

    def test_rejection_names_the_note_it_refused(self, tmp_path: Path) -> None:
        vault = _git_vault(tmp_path)
        observed = _head(vault)
        _commit_elsewhere(vault)

        with pytest.raises(VaultMovedError) as exc:
            write_note_file(vault, NOTE, "second\n", force=True, expect_head=observed)

        assert exc.value.path == NOTE


class TestDirtyTarget:
    def test_tracked_and_modified_target_is_refused(self, tmp_path: Path) -> None:
        vault = _git_vault(tmp_path)
        dirty = "edited by a human\n"
        (vault / NOTE).write_text(dirty, encoding="utf-8")

        with pytest.raises(VaultMovedError) as exc:
            write_note_file(
                vault, NOTE, "agent content\n", force=True, expect_head=_head(vault)
            )

        assert exc.value.reason == "target_has_uncommitted_changes"
        assert exc.value.retryable is False
        assert exc.value.requires_human_review is True
        assert (vault / NOTE).read_text(encoding="utf-8") == dirty

    def test_untracked_target_is_not_dirty(self, tmp_path: Path) -> None:
        """A draft nobody committed is not history. Overwriting it is allowed."""
        vault = _git_vault(tmp_path)
        draft = "10_Specs/draft.md"
        (vault / draft).write_text("draft\n", encoding="utf-8")

        write_note_file(vault, draft, "revised\n", force=True, expect_head=_head(vault))

        assert (vault / draft).read_text(encoding="utf-8") == "revised\n"

    def test_brand_new_note_is_not_blocked(self, tmp_path: Path) -> None:
        vault = _git_vault(tmp_path)

        write_note_file(vault, "10_Specs/fresh.md", "new\n", expect_head=_head(vault))

        assert (vault / "10_Specs" / "fresh.md").read_text(encoding="utf-8") == "new\n"


class TestFailsOpenOutsideGit:
    """No repo means no concurrent writer to collide with (deliberately the
    opposite default from checkpoint_guard, which fails closed)."""

    def test_non_repo_ignores_expect_head(self, tmp_path: Path) -> None:
        vault = tmp_path / "plain"
        (vault / "10_Specs").mkdir(parents=True)

        write_note_file(vault, NOTE, "content\n", expect_head="0" * 40)

        assert (vault / NOTE).read_text(encoding="utf-8") == "content\n"


class TestAtomicWriteKeepsPermissions:
    def test_written_note_matches_a_plain_write_text_mode(self, tmp_path: Path) -> None:
        reference = tmp_path / "reference.md"
        reference.write_text("x", encoding="utf-8")
        expected_mode = reference.stat().st_mode & 0o777

        written = write_note_file(tmp_path, "10_Specs/n.md", "x")

        assert written.stat().st_mode & 0o777 == expected_mode

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Windows chmod does not implement POSIX group/other mode bits (0640)",
    )
    def test_overwrite_keeps_the_existing_mode(self, tmp_path: Path) -> None:
        written = write_note_file(tmp_path, NOTE, "first")
        written.chmod(0o640)

        write_note_file(tmp_path, NOTE, "second", force=True)

        assert written.stat().st_mode & 0o777 == 0o640
        assert written.read_text(encoding="utf-8") == "second"


class TestBackwardCompatible:
    """expect_head=None is every existing caller. It must behave as before."""

    def test_no_expect_head_writes_even_with_a_dirty_tracked_target(
        self, tmp_path: Path
    ) -> None:
        vault = _git_vault(tmp_path)
        (vault / NOTE).write_text("locally edited\n", encoding="utf-8")

        write_note_file(vault, NOTE, "second\n", force=True)

        assert (vault / NOTE).read_text(encoding="utf-8") == "second\n"

    def test_no_expect_head_still_refuses_to_clobber(self, tmp_path: Path) -> None:
        write_note_file(tmp_path, NOTE, "first")

        with pytest.raises(FileExistsError):
            write_note_file(tmp_path, NOTE, "second")
