"""Tests for src/checkpoint_guard.py -- the mount-independent checkpoint guard.

The rule these encode: checkpoints are superseded, never rewritten. The deny rule
this replaces could not express it, because it had to leave ``Write`` open to
allow authorship, and ``Write`` overwrites.
"""

from __future__ import annotations

import json

from src.checkpoint_guard import (
    EDIT_TOOLS,
    GUARDED_SEGMENT,
    decide,
    handle,
    is_committed_history,
    is_guarded_path,
    render_decision,
)

WSL = "/mnt/a/Obsidian/LLM_Workspace/20_Checkpoints/2026-08-04-vault-under-git.md"
COWORK = (
    "/sessions/abc-def/mnt/Obsidian/LLM_Workspace/20_Checkpoints/"
    "2026-08-04-vault-under-git.md"
)
WINDOWS = r"A:\Obsidian\LLM_Workspace\20_Checkpoints\2026-08-04-vault-under-git.md"
ELSEWHERE = "/mnt/a/Obsidian/LLM_Workspace/00_System/backlog.md"


def _never(_p: str) -> bool:
    return False


def _always(_p: str) -> bool:
    return True


class TestPathMatchingIsMountIndependent:
    """B8: the old rule named the WSL path, so it did not bind under Cowork."""

    def test_matches_the_wsl_mount(self) -> None:
        assert is_guarded_path(WSL)

    def test_matches_the_cowork_mount(self) -> None:
        """The exact hole B8 was filed for."""
        assert is_guarded_path(COWORK)

    def test_matches_windows_separators(self) -> None:
        assert is_guarded_path(WINDOWS)

    def test_matches_a_relative_path(self) -> None:
        assert is_guarded_path("20_Checkpoints/2026-08-05-note.md")

    def test_ignores_other_vault_directories(self) -> None:
        assert not is_guarded_path(ELSEWHERE)

    def test_segment_equality_not_substring(self) -> None:
        """A sibling that merely starts the same way must not be caught."""
        assert not is_guarded_path("/vault/20_Checkpoints_archive/old.md")
        assert not is_guarded_path("/vault/my_20_Checkpoints/old.md")

    def test_a_file_named_like_the_directory_is_not_guarded(self) -> None:
        """Only parent segments count -- the last part is the filename."""
        assert not is_guarded_path("/vault/00_System/20_Checkpoints")

    def test_junk_paths_do_not_crash(self) -> None:
        for junk in (None, "", "   ", 42, {"a": 1}, []):
            assert is_guarded_path(junk) is False


class TestEditIsAlwaysDenied:
    def test_every_edit_tool_is_denied(self) -> None:
        for tool in EDIT_TOOLS:
            payload = {"tool_name": tool, "tool_input": {"file_path": WSL}}
            assert decide(payload, tracked=_always) is not None, tool

    def test_an_uncommitted_checkpoint_is_editable(self) -> None:
        """Editing the checkpoint you are still drafting is normal authorship.

        The first version of this guard keyed off existence and would have denied
        this -- blocking the correct workflow, which is how a guardrail gets
        switched off.
        """
        payload = {"tool_name": "Edit", "tool_input": {"file_path": WSL}}
        assert decide(payload, tracked=_never) is None

    def test_the_reason_says_what_to_do_instead(self) -> None:
        payload = {"tool_name": "Edit", "tool_input": {"file_path": WSL}}
        reason = decide(payload, tracked=_always)
        assert reason and "Supersede" in reason

    def test_edits_outside_checkpoints_are_allowed(self) -> None:
        payload = {"tool_name": "Edit", "tool_input": {"file_path": ELSEWHERE}}
        assert decide(payload, tracked=_always) is None


class TestTheBoundaryIsGitNotExistence:
    """ "History" means committed, not merely present on disk.

    Existence was the first version's proxy and a bad one: a session that wrote a
    checkpoint and then wanted to add a section to it would have been blocked.
    """

    def test_new_checkpoint_is_allowed(self) -> None:
        payload = {"tool_name": "Write", "tool_input": {"file_path": WSL}}
        assert decide(payload, tracked=_never) is None

    def test_overwriting_a_committed_checkpoint_is_denied(self) -> None:
        payload = {"tool_name": "Write", "tool_input": {"file_path": WSL}}
        reason = decide(payload, tracked=_always)
        assert reason and "overwrite history" in reason

    def test_write_outside_checkpoints_is_allowed_even_if_tracked(self) -> None:
        payload = {"tool_name": "Write", "tool_input": {"file_path": ELSEWHERE}}
        assert decide(payload, tracked=_always) is None


class TestIsCommittedHistoryAgainstRealGit:
    """Exit codes were measured, not assumed: 0 tracked, 1 untracked, 128 no repo."""

    def _repo(self, tmp_path):
        import subprocess

        d = tmp_path / GUARDED_SEGMENT
        d.mkdir()
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        subprocess.run(
            ["git", "-C", str(tmp_path), "config", "user.email", "t@t"], check=True
        )
        subprocess.run(
            ["git", "-C", str(tmp_path), "config", "user.name", "t"], check=True
        )
        return d

    def test_a_committed_file_is_history(self, tmp_path) -> None:
        import subprocess

        d = self._repo(tmp_path)
        f = d / "committed.md"
        f.write_text("x")
        subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "x"], check=True)
        assert is_committed_history(str(f)) is True

    def test_an_untracked_file_is_not_history(self, tmp_path) -> None:
        d = self._repo(tmp_path)
        f = d / "draft.md"
        f.write_text("x")
        assert is_committed_history(str(f)) is False

    def test_outside_a_repo_it_fails_closed(self, tmp_path) -> None:
        """Cannot tell a draft from a record -> protect. Opposite of handle()."""
        d = tmp_path / GUARDED_SEGMENT
        d.mkdir()
        (d / "orphan.md").write_text("x")
        assert is_committed_history(str(d / "orphan.md")) is True

    def test_end_to_end_through_decide_with_real_git(self, tmp_path) -> None:
        """No injection: the default path really does consult git."""
        import subprocess

        d = self._repo(tmp_path)
        committed, draft = d / "old.md", d / "new.md"
        committed.write_text("x")
        subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "x"], check=True)
        draft.write_text("y")
        assert decide(
            {"tool_name": "Edit", "tool_input": {"file_path": str(committed)}}
        )
        assert (
            decide({"tool_name": "Edit", "tool_input": {"file_path": str(draft)}})
            is None
        )


class TestUnrelatedToolsPassThrough:
    def test_read_is_never_denied(self) -> None:
        payload = {"tool_name": "Read", "tool_input": {"file_path": WSL}}
        assert decide(payload, tracked=_always) is None

    def test_bash_is_not_this_guards_business(self) -> None:
        """Bash can still touch checkpoints -- deny rules cover shell separately."""
        payload = {"tool_name": "Bash", "tool_input": {"command": f"rm {WSL}"}}
        assert decide(payload, tracked=_always) is None

    def test_missing_tool_input_is_allowed(self) -> None:
        assert decide({"tool_name": "Edit"}, tracked=_always) is None

    def test_non_dict_tool_input_is_allowed(self) -> None:
        assert decide({"tool_name": "Edit", "tool_input": "x"}, tracked=_always) is None


class TestDenyPayloadMatchesTheDocumentedProtocol:
    """Shape taken from the Claude Code hooks documentation, not invented."""

    def test_allow_prints_nothing(self) -> None:
        assert render_decision(None) is None

    def test_deny_payload_has_the_documented_keys(self) -> None:
        out = render_decision("because")
        assert out is not None
        parsed = json.loads(out)["hookSpecificOutput"]
        assert parsed["hookEventName"] == "PreToolUse"
        assert parsed["permissionDecision"] == "deny"
        assert parsed["permissionDecisionReason"] == "because"


class TestHandle:
    def test_end_to_end_deny(self) -> None:
        raw = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": COWORK}})
        out = handle(raw, tracked=_always)
        assert out and json.loads(out)["hookSpecificOutput"]["permissionDecision"] == (
            "deny"
        )

    def test_end_to_end_allow_is_silent(self) -> None:
        raw = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": ELSEWHERE}})
        assert handle(raw, tracked=_always) is None

    def test_unparseable_input_allows_and_says_so(self, capsys) -> None:
        """Fail open, but never silently -- it denies one narrow case only."""
        assert handle("{not json", tracked=_always) is None
        assert "unparseable" in capsys.readouterr().err

    def test_non_object_payload_allows_and_says_so(self, capsys) -> None:
        assert handle("[1, 2]", tracked=_always) is None
        assert "not an object" in capsys.readouterr().err
