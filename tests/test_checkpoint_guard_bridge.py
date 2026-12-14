"""Bridge-callable checkpoint guard (U5, contract 0.2).

The PreToolUse hook path in ``main`` reads a harness-specific stdin payload, so
an Ollama/Hermes runtime never inherits the protection -- the hole
``02_phase_0_bridge_guardrails.txt`` exists to close. These tests pin a
runtime-agnostic verdict function and a direct CLI entry that needs no hook
stdin: the same rule, callable as a bridge.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.checkpoint_guard import (
    GUARDED_SEGMENT,
    check_file,
    decide,
    is_committed_history,
)


def _repo_with(vault: Path, *, committed: list[str], draft: list[str]) -> None:
    import subprocess

    guarded = vault / GUARDED_SEGMENT
    guarded.mkdir(parents=True, exist_ok=True)
    for name in committed + draft:
        (guarded / name).write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    subprocess.run(["git", "-C", str(vault), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(vault), "config", "user.name", "t"], check=True)
    if committed:
        subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(vault), "commit", "-qm", "seed"], check=True)
    for name in draft:
        (guarded / name).write_text("y\n", encoding="utf-8")


class TestCheckFileVerdict:
    def test_edit_of_committed_checkpoint_is_denied(self, tmp_path: Path) -> None:
        _repo_with(tmp_path, committed=["old.md"], draft=[])
        verdict = check_file(
            str(tmp_path / GUARDED_SEGMENT / "old.md"), tool_name="Edit"
        )
        assert verdict.allowed is False
        assert "Supersede" in verdict.reason
        assert verdict.reason is not None

    def test_write_over_committed_checkpoint_is_denied(self, tmp_path: Path) -> None:
        _repo_with(tmp_path, committed=["old.md"], draft=[])
        verdict = check_file(
            str(tmp_path / GUARDED_SEGMENT / "old.md"), tool_name="Write"
        )
        assert verdict.allowed is False
        assert "overwrite history" in verdict.reason

    def test_editing_a_draft_checkpoint_is_allowed(self, tmp_path: Path) -> None:
        _repo_with(tmp_path, committed=[], draft=["draft.md"])
        verdict = check_file(
            str(tmp_path / GUARDED_SEGMENT / "draft.md"), tool_name="Edit"
        )
        assert verdict.allowed is True
        assert verdict.reason is None

    def test_paths_outside_checkpoints_are_allowed(self, tmp_path: Path) -> None:
        _repo_with(tmp_path, committed=["old.md"], draft=[])
        verdict = check_file(
            str(tmp_path / "00_System" / "backlog.md"), tool_name="Edit"
        )
        assert verdict.allowed is True

    def test_read_tool_is_never_denied(self, tmp_path: Path) -> None:
        _repo_with(tmp_path, committed=["old.md"], draft=[])
        verdict = check_file(
            str(tmp_path / GUARDED_SEGMENT / "old.md"), tool_name="Read"
        )
        assert verdict.allowed is True

    def test_verdict_agrees_with_decide(self, tmp_path: Path) -> None:
        """Same rule as the hook path, same answer -- one source of truth."""
        _repo_with(tmp_path, committed=["old.md"], draft=[])
        path = str(tmp_path / GUARDED_SEGMENT / "old.md")
        expected = decide(
            {"tool_name": "Edit", "tool_input": {"file_path": path}},
            tracked=is_committed_history,
        )
        verdict = check_file(path, tool_name="Edit")
        assert (verdict.reason is not None) == (expected is not None)


class TestDirectCLI:
    def test_cli_denies_without_stdin(self, tmp_path: Path, capsys) -> None:
        import sys

        from src.checkpoint_guard import main

        _repo_with(tmp_path, committed=["old.md"], draft=[])
        path = str(tmp_path / GUARDED_SEGMENT / "old.md")
        with pytest.raises(SystemExit) as exc:
            main(["--check-file", path, "--tool", "Edit"])
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "deny" in out.lower()
        assert "Supersede" in out

    def test_cli_allows_cleanly(self, tmp_path: Path, capsys) -> None:
        from src.checkpoint_guard import main

        _repo_with(tmp_path, committed=[], draft=["draft.md"])
        path = str(tmp_path / GUARDED_SEGMENT / "draft.md")
        main(["--check-file", path, "--tool", "Edit"])
        out = capsys.readouterr().out
        assert "allow" in out.lower()
