"""B8: checkpoint immutability must live in the single writer, not one hook.

``checkpoint_guard.check_file`` was built "bridge-callable" but nothing ever
called it from ``write_note_file`` -- the single writer every bridge routes
through (U-WRITE-01/02). So a Claude Code ``PreToolUse`` hook denied rewriting
a committed checkpoint, but any other runtime calling the writer directly
(Cowork, a future write-capable agent) inherited nothing. This closes that gap
at the writer, unconditionally -- unlike ``expect_head``, this check is not
opt-in, because there is no benign reason to rewrite committed history.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src._vault import VaultMovedError, write_note_file

CHECKPOINT = "20_Checkpoints/2026-08-13_example.md"


def _git(vault: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(vault), *args], check=True, capture_output=True, text=True
    )


def _git_vault_with_committed_checkpoint(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "20_Checkpoints").mkdir(parents=True)
    (vault / CHECKPOINT).write_text("what we believed then\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(vault)], check=True, capture_output=True)
    _git(vault, "config", "user.email", "t@t")
    _git(vault, "config", "user.name", "t")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "initial")
    return vault


class TestCommittedCheckpointIsImmutable:
    def test_overwriting_a_tracked_checkpoint_is_refused(self, tmp_path: Path) -> None:
        vault = _git_vault_with_committed_checkpoint(tmp_path)

        with pytest.raises(VaultMovedError) as exc:
            write_note_file(vault, CHECKPOINT, "rewritten\n", force=True)

        assert exc.value.reason == "checkpoint_immutable"
        assert exc.value.retryable is False
        assert exc.value.requires_human_review is True
        assert (vault / CHECKPOINT).read_text(
            encoding="utf-8"
        ) == "what we believed then\n"

    def test_refusal_names_the_checkpoint_it_refused(self, tmp_path: Path) -> None:
        vault = _git_vault_with_committed_checkpoint(tmp_path)

        with pytest.raises(VaultMovedError) as exc:
            write_note_file(vault, CHECKPOINT, "rewritten\n", force=True)

        assert exc.value.path == CHECKPOINT

    def test_applies_even_without_expect_head(self, tmp_path: Path) -> None:
        """Unlike the concurrency guard, this check is not opt-in."""
        vault = _git_vault_with_committed_checkpoint(tmp_path)

        with pytest.raises(VaultMovedError):
            write_note_file(vault, CHECKPOINT, "rewritten\n", force=True)


class TestDraftCheckpointIsEditable:
    def test_overwriting_an_uncommitted_checkpoint_is_allowed(
        self, tmp_path: Path
    ) -> None:
        vault = tmp_path / "vault"
        (vault / "20_Checkpoints").mkdir(parents=True)
        subprocess.run(
            ["git", "init", "-q", str(vault)], check=True, capture_output=True
        )
        (vault / CHECKPOINT).write_text("draft\n", encoding="utf-8")

        write_note_file(vault, CHECKPOINT, "revised draft\n", force=True)

        assert (vault / CHECKPOINT).read_text(encoding="utf-8") == "revised draft\n"


class TestFailsOpenOutsideGit:
    """No repo means no committed history to violate -- same reasoning as the
    concurrency guard's D2 (test_vault_write_guard.py), applied here too."""

    def test_a_checkpoint_outside_any_git_repo_is_not_blocked(
        self, tmp_path: Path
    ) -> None:
        vault = tmp_path / "plain"
        (vault / "20_Checkpoints").mkdir(parents=True)
        (vault / CHECKPOINT).write_text("first\n", encoding="utf-8")

        write_note_file(vault, CHECKPOINT, "second\n", force=True)

        assert (vault / CHECKPOINT).read_text(encoding="utf-8") == "second\n"


class TestGuardIsScopedToCheckpoints:
    def test_a_tracked_note_outside_checkpoints_is_unaffected(
        self, tmp_path: Path
    ) -> None:
        vault = tmp_path / "vault"
        (vault / "10_Specs").mkdir(parents=True)
        note = "10_Specs/n.md"
        (vault / note).write_text("first\n", encoding="utf-8")
        subprocess.run(
            ["git", "init", "-q", str(vault)], check=True, capture_output=True
        )
        _git(vault, "config", "user.email", "t@t")
        _git(vault, "config", "user.name", "t")
        _git(vault, "add", "-A")
        _git(vault, "commit", "-qm", "initial")

        write_note_file(vault, note, "second\n", force=True)

        assert (vault / note).read_text(encoding="utf-8") == "second\n"
