"""Structured rejection fields for B13 writes (U3).

U1 gave ``VaultMovedError`` both SHAs. U3 adds a machine-readable ``reason``
plus ``retryable`` / ``requires_human_review`` flags so telemetry and future
``write_vault_change`` can act on the rejection without parsing prose.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.update_session_pack import VaultMovedError, update_session_pack


def _vault(tmp_path: Path) -> Path:
    """A minimal vault that is also a git repo with one commit."""
    vault = tmp_path / "vault"
    (vault / "20_Checkpoints").mkdir(parents=True)
    (vault / "20_Checkpoints" / "cp.md").write_text(
        "---\ntitle: A Checkpoint\ntype: checkpoint\n---\n\n# A Checkpoint\n",
        encoding="utf-8",
    )
    (vault / "00_System").mkdir(parents=True)
    (vault / "00_System" / "session-pack.md").write_text(
        "old pack\n\n## Validation\n\n- old\n", encoding="utf-8"
    )
    for args in (
        ["git", "init", "-q", str(vault)],
        ["git", "-C", str(vault), "config", "user.email", "t@t"],
        ["git", "-C", str(vault), "config", "user.name", "t"],
        ["git", "-C", str(vault), "add", "-A"],
        ["git", "-C", str(vault), "commit", "-qm", "initial"],
    ):
        subprocess.run(args, check=True, capture_output=True)
    return vault


def _head(vault: Path) -> str:
    out = subprocess.run(
        ["git", "-C", str(vault), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def _commit_something(vault: Path, name: str = "other.md") -> None:
    """Simulate a concurrent session committing between read and write."""
    (vault / "00_System" / name).write_text("from another session\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(vault), "commit", "-qm", "concurrent"],
        check=True,
        capture_output=True,
    )


def _update(vault: Path, **kw):
    return update_session_pack(
        vault,
        "cp",
        ["- a file"],
        ["1. a question"],
        test_count=437,
        black_files=50,
        **kw,
    )


class TestStaleHeadSetsReasonAndFlags:
    def test_stale_head_sets_reason_and_flags(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)
        observed = _head(vault)
        _commit_something(vault)

        with pytest.raises(VaultMovedError) as exc:
            _update(vault, expect_head=observed)

        assert exc.value.reason == "stale_vault_revision"
        assert exc.value.retryable is True
        assert exc.value.requires_human_review is False
        assert exc.value.expected_head == observed
        assert exc.value.actual_head == _head(vault)


class TestDirtySessionPack:
    def test_dirty_session_pack_sets_target_has_uncommitted_changes(
        self, tmp_path: Path
    ) -> None:
        vault = _vault(tmp_path)
        observed = _head(vault)

        pack = vault / "00_System" / "session-pack.md"
        dirty_state = "locally edited by another session\n"
        pack.write_text(dirty_state, encoding="utf-8")

        with pytest.raises(VaultMovedError) as exc:
            _update(vault, expect_head=observed)

        assert exc.value.reason == "target_has_uncommitted_changes"
        assert exc.value.retryable is False
        assert exc.value.requires_human_review is True
        assert pack.read_text(encoding="utf-8") == dirty_state


class TestMessageStatesTheActualReason:
    """The prose must say what the structured ``reason`` says (D1).

    Found by running the real runner on 2026-08-10: a dirty target printed
    ``expected HEAD 3a9696b..., actual HEAD 3a9696b...`` -- the *same* SHA
    twice, under a sentence claiming the vault had moved. It had not moved;
    the target had uncommitted changes. An operator reading that message would
    go looking for a concurrent commit that does not exist.

    A rejection an operator cannot act on is barely better than no rejection,
    so the message is part of the contract, not decoration.
    """

    def test_dirty_target_message_does_not_claim_the_vault_moved(
        self, tmp_path: Path
    ) -> None:
        vault = _vault(tmp_path)
        observed = _head(vault)
        (vault / "00_System" / "session-pack.md").write_text(
            "locally edited\n", encoding="utf-8"
        )

        with pytest.raises(VaultMovedError) as exc:
            _update(vault, expect_head=observed)

        message = str(exc.value)
        assert "moved" not in message.lower()
        assert "uncommitted" in message.lower()
        assert "00_System/session-pack.md" in message

    def test_dirty_target_message_does_not_print_the_same_sha_twice(
        self, tmp_path: Path
    ) -> None:
        vault = _vault(tmp_path)
        observed = _head(vault)
        (vault / "00_System" / "session-pack.md").write_text(
            "locally edited\n", encoding="utf-8"
        )

        with pytest.raises(VaultMovedError) as exc:
            _update(vault, expect_head=observed)

        assert str(exc.value).count(observed) <= 1

    def test_stale_head_message_still_names_both_revisions(
        self, tmp_path: Path
    ) -> None:
        vault = _vault(tmp_path)
        observed = _head(vault)
        _commit_something(vault)

        with pytest.raises(VaultMovedError) as exc:
            _update(vault, expect_head=observed)

        message = str(exc.value)
        assert "moved" in message.lower()
        assert observed in message
        assert _head(vault) in message


class TestNonRepoFailsOpenOnDirtyCheck:
    def test_non_repo_ignores_dirty_check(self, tmp_path: Path) -> None:
        vault = tmp_path / "plain"
        (vault / "20_Checkpoints").mkdir(parents=True)
        (vault / "20_Checkpoints" / "cp.md").write_text(
            "---\ntitle: A Checkpoint\ntype: checkpoint\n---\n", encoding="utf-8"
        )
        (vault / "00_System").mkdir(parents=True)
        (vault / "00_System" / "session-pack.md").write_text(
            "local edit\n\n## Validation\n\n- old\n", encoding="utf-8"
        )

        pack = _update(vault, expect_head="0" * 40)
        assert "437 passed" in pack.read_text(encoding="utf-8")
