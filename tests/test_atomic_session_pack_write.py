"""Tests for the atomic write primitive introduced in U2 (B13).

The guard in U1 (`expect_head` / `VaultMovedError`) protects against a stale
revision overwriting a newer commit. U2 hardens the *write itself*: the pack
must never be left partially written. If the atomic replace fails, the
original file stays intact and the exception propagates to the caller.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.update_session_pack import atomic_write_text, update_session_pack


def _vault(tmp_path: Path) -> Path:
    """A minimal vault with a checkpoint and an existing session-pack."""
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
    return vault


class TestUpdateSessionPackUsesAtomicWrite:
    def test_flow_still_writes_expected_content(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The functional contract is unchanged: the pack gets the new content."""
        calls: list[tuple[Path, str]] = []
        original = atomic_write_text

        def spy(path: Path, content: str) -> None:
            calls.append((path, content))
            original(path, content)

        monkeypatch.setattr("src.update_session_pack.atomic_write_text", spy)
        vault = _vault(tmp_path)

        pack = update_session_pack(
            vault,
            "cp",
            ["- a file"],
            ["1. a question"],
            test_count=437,
            black_files=50,
        )

        assert (
            calls
        ), "update_session_pack did not route the write through atomic_write_text"
        written_path, written_content = calls[-1]
        assert written_path == vault / "00_System" / "session-pack.md"
        assert "437 passed" in written_content
        assert pack.read_bytes().decode("utf-8") == written_content


class TestAtomicWriteText:
    def test_writes_content_on_success(self, tmp_path: Path) -> None:
        target = tmp_path / "session-pack.md"
        target.write_text("old\n", encoding="utf-8")
        atomic_write_text(target, "# new\n")
        assert target.read_text(encoding="utf-8") == "# new\n"

    def test_does_not_clobber_on_replace_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = tmp_path / "session-pack.md"
        target.write_text("original\n", encoding="utf-8")

        def failing_replace(src: str, dst: str) -> None:
            raise OSError("simulated replace failure")

        # Patched where atomic_write_text is *defined* (U-WRITE-02 moved it to
        # _vault so every note write shares it). update_session_pack still
        # re-exports the function; only the patch target follows the code.
        monkeypatch.setattr("src._vault.os.replace", failing_replace)

        with pytest.raises(OSError, match="simulated replace failure"):
            atomic_write_text(target, "would-be-new\n")

        assert target.read_text(encoding="utf-8") == "original\n"
