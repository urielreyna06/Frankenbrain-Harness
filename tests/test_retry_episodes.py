"""Tests for src/retry_episodes.py -- B7's episode detector.

Fixtures use error strings EXTRACTED from real 2026-08-05 transcripts. The
`[Fact-Forcing Gate]` text is quoted verbatim from a real errored tool_result,
because the previous module in this area was wrong for assuming what a real field
meant rather than reading one.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from src.retry_episodes import (
    DENIED,
    EXIT,
    GATE,
    HOOK_DENIED,
    OTHER,
    TIMEOUT,
    WORKFLOW_KINDS,
    Episode,
    Failure,
    classify,
    render,
    scan_file,
    scan_transcripts,
)

# EXTRACTED verbatim from a real errored tool_result, session 13c21a5a.
GATE_TEXT = (
    "[Fact-Forcing Gate]\n\nQuote the user's current instruction verbatim.\n"
    "Then retry the same operation."
)

# EXTRACTED from a real errored tool_result, session 3ea0a36e (2026-08-30).
# A hook that RAN and returned a deny decision is surfaced by the harness as a
# "hook error" -- the wrapper resolves CLAUDE_PLUGIN_ROOT fine and the inner
# hook blocks the command. That is a gate, not a broken hook.
HOOK_DENIED_TEXT = (
    "PreToolUse:Bash hook error: [node -e \"const p=require('path');"
    "const r=(()=>{var e=process.env.CLAUDE_PLUGIN_ROOT;"
    '..."]: BLOCKED: --no-verify flag is not allowed with git commit. '
    "Git hooks must not be bypassed."
)


def _use(tool: str, tid: str, ts: str) -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "content": [{"type": "tool_use", "id": tid, "name": tool, "input": {}}]
        },
    }


def _result(tid: str, ts: str, *, error: bool, content: str = "ok") -> dict:
    return {
        "type": "user",
        "timestamp": ts,
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tid,
                    "is_error": error,
                    "content": content,
                }
            ]
        },
    }


def _write(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


class TestClassify:
    """One is_error flag covers three different problems. Keep them apart."""

    def test_gate_interception(self) -> None:
        assert classify(GATE_TEXT) == GATE

    def test_timeout(self) -> None:
        assert classify("Exit code 143\nCommand timed out after 2m 0s") == TIMEOUT

    def test_nonzero_exit(self) -> None:
        assert classify("Exit code 127\n=== ISSUES ===") == EXIT

    def test_unknown_is_not_forced_into_a_bucket(self) -> None:
        assert classify("something else entirely") == OTHER

    def test_hook_denial_is_a_workflow_kind(self) -> None:
        assert classify(HOOK_DENIED_TEXT) == HOOK_DENIED
        assert HOOK_DENIED in WORKFLOW_KINDS

    def test_hook_denial_is_not_a_broken_hook(self) -> None:
        assert classify(HOOK_DENIED_TEXT) != OTHER

    def test_accepts_block_list_content(self) -> None:
        assert classify([{"type": "text", "text": GATE_TEXT}]) == GATE

    def test_junk_content_does_not_crash(self) -> None:
        for junk in (None, 42, {"a": 1}):
            assert classify(junk) == OTHER


class TestEpisodeGrouping:
    """The correction that motivated this module: episodes, not sessions."""

    def test_failures_close_together_are_one_episode(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Write", "t1", "2026-08-04T10:00:00Z"),
                _result("t1", "2026-08-04T10:00:10Z", error=True, content=GATE_TEXT),
                _use("Write", "t2", "2026-08-04T10:02:00Z"),
                _result("t2", "2026-08-04T10:02:10Z", error=True, content=GATE_TEXT),
                _use("Write", "t3", "2026-08-04T10:05:00Z"),
                _result("t3", "2026-08-04T10:07:25Z", error=False),
            ],
        )
        episodes = scan_file(tmp_path / "s.jsonl")
        assert len(episodes) == 1
        assert episodes[0].attempts == 2

    def test_failures_far_apart_are_separate_episodes(self, tmp_path: Path) -> None:
        """A 31-hour session is not one long episode -- the whole point."""
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Bash", "t1", "2026-08-04T10:00:00Z"),
                _result(
                    "t1", "2026-08-04T10:00:05Z", error=True, content="Exit code 2"
                ),
                _use("Bash", "t2", "2026-08-04T18:00:00Z"),
                _result(
                    "t2", "2026-08-04T18:00:05Z", error=True, content="Exit code 2"
                ),
            ],
        )
        assert len(scan_file(tmp_path / "s.jsonl")) == 2

    def test_gap_threshold_is_configurable(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Bash", "t1", "2026-08-04T10:00:00Z"),
                _result(
                    "t1", "2026-08-04T10:00:00Z", error=True, content="Exit code 2"
                ),
                _use("Bash", "t2", "2026-08-04T10:30:00Z"),
                _result(
                    "t2", "2026-08-04T10:30:00Z", error=True, content="Exit code 2"
                ),
            ],
        )
        assert len(scan_file(tmp_path / "s.jsonl", gap=timedelta(minutes=10))) == 2
        assert len(scan_file(tmp_path / "s.jsonl", gap=timedelta(minutes=60))) == 1


class TestTheLabelledCase:
    """The 2026-08-04 shape: ~7m25s and several retries for ONE file write.

    This is B7's positive control. A detector that cannot see this shape is
    measuring the wrong thing -- the rule that came out of `skill_attribution`
    being wrong about a field whose known counter-example went untested.
    """

    def test_the_seven_minute_file_write_is_one_episode(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Write", "t1", "2026-08-04T10:00:00Z"),
                _result("t1", "2026-08-04T10:00:30Z", error=True, content=GATE_TEXT),
                _use("Write", "t2", "2026-08-04T10:02:00Z"),
                _result("t2", "2026-08-04T10:02:30Z", error=True, content=GATE_TEXT),
                _use("Write", "t3", "2026-08-04T10:05:00Z"),
                _result("t3", "2026-08-04T10:05:30Z", error=True, content=GATE_TEXT),
                _use("Write", "t4", "2026-08-04T10:07:00Z"),
                _result("t4", "2026-08-04T10:07:25Z", error=False),
            ],
        )
        episodes = scan_file(tmp_path / "s.jsonl")
        assert len(episodes) == 1
        e = episodes[0]
        assert e.attempts == 3
        assert e.kinds()[GATE] == 3
        assert e.tools()["Write"] == 3
        # First failure 10:00:30 -> resolved 10:07:25 == 6m55s of the ~7m25s.
        assert e.minutes is not None and 6.5 < e.minutes < 7.5


class TestSpanRunsToResolution:
    def test_minutes_measured_to_first_success_not_last_failure(
        self, tmp_path: Path
    ) -> None:
        """The cost is time to complete the thing, not time until it last failed."""
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Write", "t1", "2026-08-04T10:00:00Z"),
                _result("t1", "2026-08-04T10:00:00Z", error=True, content=GATE_TEXT),
                _use("Write", "t2", "2026-08-04T10:04:00Z"),
                _result("t2", "2026-08-04T10:04:00Z", error=False),
            ],
        )
        assert scan_file(tmp_path / "s.jsonl")[0].minutes == 4.0

    def test_unresolved_episode_falls_back_to_last_failure(
        self, tmp_path: Path
    ) -> None:
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Write", "t1", "2026-08-04T10:00:00Z"),
                _result("t1", "2026-08-04T10:00:00Z", error=True, content=GATE_TEXT),
                _use("Write", "t2", "2026-08-04T10:03:00Z"),
                _result("t2", "2026-08-04T10:03:00Z", error=True, content=GATE_TEXT),
            ],
        )
        assert scan_file(tmp_path / "s.jsonl")[0].minutes == 3.0


class TestOutOfOrderTimestamps:
    """The first real run produced -328.8 minutes. Every fixture was monotonic.

    Transcripts are not guaranteed chronological -- resumption and compaction
    reinsert records -- so a "resolution" can carry a timestamp earlier than the
    failure it resolves. A negative duration is not a small error; it means the
    two timestamps are not comparable.
    """

    def test_a_backwards_span_is_unknown_not_negative(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Bash", "t1", "2026-08-04T18:00:00Z"),
                _result("t1", "2026-08-04T18:00:00Z", error=True, content=GATE_TEXT),
                # success reinserted from an earlier point in the conversation
                _use("Bash", "t2", "2026-08-04T12:30:00Z"),
                _result("t2", "2026-08-04T12:30:00Z", error=False),
            ],
        )
        assert scan_file(tmp_path / "s.jsonl")[0].minutes is None

    def test_render_shows_a_question_mark_and_explains(self) -> None:
        e = Episode(session="s")
        e.failures = [Failure(when=None, kind=GATE, tool="Write", excerpt="x")]
        out = render([e])
        assert "?" in out
        assert "not always in chronological order" in out


class TestPermissionDenialIsItsOwnKind:
    """Found in `other` on the first real run: five failures in one episode."""

    DENIAL = (
        "Permission for this action was denied by the Claude Code auto mode "
        "classifier. Reason: [Merge Without Review] The agent attempted to merge"
    )

    def test_classifier_denials_are_named(self) -> None:
        assert classify(self.DENIAL) == DENIED

    def test_denials_count_as_workflow_cost_like_gates(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Bash", "t1", "2026-08-04T10:00:00Z"),
                _result("t1", "2026-08-04T10:00:00Z", error=True, content=self.DENIAL),
                _use("Bash", "t2", "2026-08-04T10:01:00Z"),
                _result(
                    "t2", "2026-08-04T10:01:00Z", error=True, content="Exit code 2"
                ),
            ],
        )
        e = scan_file(tmp_path / "s.jsonl")[0]
        assert e.workflow_cost() == 1  # the denial, not the failing command

    def test_a_failing_command_is_not_a_workflow_cost(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "s.jsonl",
            [
                _use("Bash", "t1", "2026-08-04T10:00:00Z"),
                _result(
                    "t1", "2026-08-04T10:00:00Z", error=True, content="Exit code 1"
                ),
            ],
        )
        assert scan_file(tmp_path / "s.jsonl")[0].workflow_cost() == 0


class TestScanTranscripts:
    def test_missing_root_is_empty(self, tmp_path: Path) -> None:
        assert scan_transcripts(tmp_path / "nope") == []

    def test_subagent_logs_are_skipped(self, tmp_path: Path) -> None:
        rec = [
            _use("Bash", "t1", "2026-08-04T10:00:00Z"),
            _result("t1", "2026-08-04T10:00:00Z", error=True, content="Exit code 2"),
        ]
        _write(tmp_path / "main.jsonl", rec)
        _write(tmp_path / "subagents" / "agent-x.jsonl", rec)
        assert len(scan_transcripts(tmp_path)) == 1

    def test_worst_episode_first(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "a.jsonl",
            [
                _use("Bash", "t1", "2026-08-04T10:00:00Z"),
                _result(
                    "t1", "2026-08-04T10:00:00Z", error=True, content="Exit code 2"
                ),
            ],
        )
        _write(
            tmp_path / "b.jsonl",
            [
                _use("Write", "t1", "2026-08-04T10:00:00Z"),
                _result("t1", "2026-08-04T10:00:00Z", error=True, content=GATE_TEXT),
                _use("Write", "t2", "2026-08-04T10:01:00Z"),
                _result("t2", "2026-08-04T10:01:00Z", error=True, content=GATE_TEXT),
            ],
        )
        assert scan_transcripts(tmp_path)[0].attempts == 2


class TestRenderRefusesToJudge:
    """`skill_attribution` claimed a verdict the data did not carry. Not again."""

    def test_empty_result_states_its_own_limit(self) -> None:
        out = render([])
        assert "NOT evidence" in out

    def test_report_disclaims_wastefulness(self) -> None:
        e = Episode(session="s")
        e.failures = [Failure(when=None, kind=GATE, tool="Write", excerpt="x")]
        out = render([e])
        assert "does NOT say an episode was wasteful" in out
        assert "records no judgement" in out

    def test_separates_gate_interceptions_from_plain_failures(self) -> None:
        gate = Episode(session="g")
        gate.failures = [Failure(when=None, kind=GATE, tool="Write", excerpt="x")]
        shell = Episode(session="s")
        shell.failures = [Failure(when=None, kind=EXIT, tool="Bash", excerpt="y")]
        out = render([gate, shell])
        assert "harness refusal (gate or classifier denial): 1" in out
