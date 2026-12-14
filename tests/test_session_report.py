"""Tests for src/session_report.py -- the consumer that closes SOUL #4's half-loop.

Fixtures use shapes EXTRACTED from real transcripts: `attributionSkill` as a
top-level key, `Agent` (not `Task`) as the dispatch tool, `[Fact-Forcing Gate]` as
verbatim error content. Every one of those was got wrong at least once on
2026-08-05 by assuming instead of reading.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.session_report import SessionSummary, render, scan, summarise_file

GATE_TEXT = (
    "[Fact-Forcing Gate]\n\nQuote the user's current instruction verbatim.\n"
    "Then retry the same operation."
)


def _skill(name: str, ts: str = "2026-08-05T10:00:00Z") -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": "s1",
                    "name": "Skill",
                    "input": {"skill": name},
                }
            ]
        },
    }


def _agent(name: str, ts: str = "2026-08-05T10:01:00Z") -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "id": "a1",
                    "name": "Agent",
                    "input": {"subagent_type": name, "prompt": "..."},
                }
            ]
        },
    }


def _attributed(skill: str, ts: str = "2026-08-05T10:02:00Z") -> dict:
    return {
        "type": "assistant",
        "timestamp": ts,
        "attributionSkill": skill,
        "message": {"content": [{"type": "text", "text": "..."}]},
    }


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


class TestSummarisesOneSession:
    def test_counts_skills_agents_and_records(self, tmp_path: Path) -> None:
        p = tmp_path / "s.jsonl"
        _write(
            p, [_skill("council"), _agent("python-reviewer"), _attributed("council")]
        )
        s = summarise_file(p)
        assert s.skills_fired == ["council"]
        assert s.agents_dispatched == ["python-reviewer"]
        assert s.records == 3

    def test_uses_the_Agent_tool_name_not_Task(self, tmp_path: Path) -> None:
        """The bug that made a whole measurement worthless for a day."""
        p = tmp_path / "s.jsonl"
        _write(p, [_agent("security-reviewer")])
        assert summarise_file(p).agents_dispatched == ["security-reviewer"]

    def test_occupancy_is_counted_per_skill(self, tmp_path: Path) -> None:
        p = tmp_path / "s.jsonl"
        _write(p, [_attributed("a"), _attributed("a"), _attributed("b")])
        s = summarise_file(p)
        assert s.occupancy == {"a": 2, "b": 1}
        assert s.turns_loaded == 3
        assert s.heaviest == ("a", 2)

    def test_no_occupancy_means_no_heaviest(self, tmp_path: Path) -> None:
        p = tmp_path / "s.jsonl"
        _write(p, [_skill("x")])
        assert summarise_file(p).heaviest is None


class TestFrictionIsSeparatedByCause:
    """A failing command is not a workflow cost. Only a harness refusal is."""

    def test_gate_interceptions_count_as_refusals(self, tmp_path: Path) -> None:
        p = tmp_path / "s.jsonl"
        _write(
            p,
            [
                _use("Write", "t1", "2026-08-05T10:00:00Z"),
                _result("t1", "2026-08-05T10:00:10Z", error=True, content=GATE_TEXT),
                _use("Write", "t2", "2026-08-05T10:01:00Z"),
                _result("t2", "2026-08-05T10:01:10Z", error=True, content=GATE_TEXT),
                _use("Write", "t3", "2026-08-05T10:02:00Z"),
                _result("t3", "2026-08-05T10:02:10Z", error=False),
            ],
        )
        s = summarise_file(p)
        assert s.refusals == 2
        assert len(s.stuck_episodes) == 1

    def test_a_failing_command_is_not_a_refusal(self, tmp_path: Path) -> None:
        p = tmp_path / "s.jsonl"
        _write(
            p,
            [
                _use("Bash", "t1", "2026-08-05T10:00:00Z"),
                _result(
                    "t1", "2026-08-05T10:00:10Z", error=True, content="Exit code 1"
                ),
                _use("Bash", "t2", "2026-08-05T10:01:00Z"),
                _result(
                    "t2", "2026-08-05T10:01:10Z", error=True, content="Exit code 1"
                ),
            ],
        )
        s = summarise_file(p)
        assert s.refusals == 0
        assert len(s.stuck_episodes) == 1  # still friction, just not a refusal

    def test_a_single_failure_is_not_a_stuck_episode(self, tmp_path: Path) -> None:
        p = tmp_path / "s.jsonl"
        _write(
            p,
            [
                _use("Bash", "t1", "2026-08-05T10:00:00Z"),
                _result(
                    "t1", "2026-08-05T10:00:10Z", error=True, content="Exit code 1"
                ),
            ],
        )
        assert summarise_file(p).stuck_episodes == []


class TestScan:
    def test_missing_root_is_empty(self, tmp_path: Path) -> None:
        assert scan(tmp_path / "nope") == []

    def test_subagent_logs_are_skipped(self, tmp_path: Path) -> None:
        _write(tmp_path / "main.jsonl", [_skill("a")])
        _write(tmp_path / "subagents" / "agent-x.jsonl", [_skill("b")])
        assert [s.session for s in scan(tmp_path)] == ["main"]

    def test_newest_session_first(self, tmp_path: Path) -> None:
        _write(tmp_path / "old.jsonl", [_skill("a", ts="2026-08-01T10:00:00Z")])
        _write(tmp_path / "new.jsonl", [_skill("b", ts="2026-08-09T10:00:00Z")])
        assert [s.session for s in scan(tmp_path)] == ["new", "old"]

    def test_undated_sessions_sort_last_without_crashing(self, tmp_path: Path) -> None:
        """Real transcripts contain records with no timestamp."""
        _write(tmp_path / "dated.jsonl", [_skill("a", ts="2026-08-01T10:00:00Z")])
        _write(tmp_path / "undated.jsonl", [{"type": "assistant", "message": {}}])
        assert [s.session for s in scan(tmp_path)] == ["dated", "undated"]


class TestRenderRefusesToScore:
    """One figure would hide which number is the bad one.

    That is the failure the keyword evaluator was retired over, and the reason
    this report composes three instruments without collapsing them.
    """

    def test_no_score_is_produced(self) -> None:
        s = SessionSummary(session="x", records=10, occupancy={"a": 5})
        out = render([s])
        assert "score" not in out.lower() or "No score" in out

    def test_states_that_occupancy_is_not_usefulness(self) -> None:
        s = SessionSummary(session="x", occupancy={"a": 5})
        out = render([s])
        assert "not turns it helped" in out or "LOADED, not" in out

    def test_empty_result_does_not_claim_no_sessions_ran(self) -> None:
        out = render([])
        assert "NOT evidence" in out

    def test_empty_result_is_explicit_no_data(self) -> None:
        assert render([]).startswith("NO_DATA")

    def test_session_without_records_is_no_data_not_zeros(self) -> None:
        out = render([SessionSummary(session="empty")])
        assert "NO_DATA" in out
        assert "0 records" in out and "tool calls" not in out.split("across")[0]

    def test_reports_the_heaviest_context_holder(self) -> None:
        s = SessionSummary(session="x", occupancy={"light": 1, "heavy": 9})
        out = render([s])
        assert "heavy" in out and "90%" in out


class TestLabeledLine:
    """T14: a session referenced by the labeled sample gets one `labeled:` line."""

    def test_session_with_labels_renders_line(self) -> None:
        s = SessionSummary(session="b257c11a-3428-4fce-b45a-3a718e7ce062")
        labels = {"b257c11a-3428-4fce-b45a-3a718e7ce062": "used:2"}
        out = render([s], labels=labels)
        assert "labeled: used:2" in out

    def test_session_without_labels_renders_nothing_new(self) -> None:
        s = SessionSummary(session="other-session")
        out = render([s], labels={})
        assert "labeled:" not in out
