"""Tests for src/skill_usage_hook.py -- PostToolUse capture of skill fires."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.skill_usage_hook import (
    append_event,
    build_fire_event,
    extract_skill_name,
    handle,
    main,
)
from src.telemetry import is_canonical_event


def _payload(tool_name: str = "Skill", tool_input: object = None, **extra) -> dict:
    return {
        "session_id": "sess-1",
        "cwd": "/repo",
        "hook_event_name": "PostToolUse",
        "tool_name": tool_name,
        "tool_input": {"skill": "council"} if tool_input is None else tool_input,
        **extra,
    }


class TestExtractSkillName:
    def test_reads_primary_key(self) -> None:
        assert extract_skill_name({"skill": "council"}) == "council"

    def test_falls_back_through_plausible_keys(self) -> None:
        assert extract_skill_name({"name": "code-tour"}) == "code-tour"
        assert extract_skill_name({"skill_name": "debugger"}) == "debugger"
        assert extract_skill_name({"command": "council"}) == "council"

    def test_bare_string_input(self) -> None:
        assert extract_skill_name("council") == "council"

    def test_strips_whitespace(self) -> None:
        assert extract_skill_name({"skill": "  council  "}) == "council"

    def test_unknown_shape_returns_none(self) -> None:
        """None must never be coerced into a plausible-looking name."""
        assert extract_skill_name({"unexpected": "council"}) is None
        assert extract_skill_name({"skill": ""}) is None
        assert extract_skill_name(None) is None
        assert extract_skill_name(42) is None


class TestBuildFireEvent:
    def test_records_skill_and_session(self) -> None:
        entry = build_fire_event(_payload(), now="2026-08-04T21:00:00.000Z")
        assert is_canonical_event(entry)
        assert entry["event_type"] == "skill_fire"
        assert entry["timestamp"] == "2026-08-04T21:00:00.000Z"
        assert entry["session_id"] == "sess-1"
        assert entry["payload"]["skill"] == "council"
        assert entry["payload"]["cwd"] == "/repo"

    def test_envelope_carries_actor_and_unknown_outcome(self) -> None:
        """runtime identifies the harness; outcome stays honestly unknown."""
        entry = build_fire_event(_payload())
        assert entry is not None
        assert entry["actor"] == {
            "runtime": "claude-code",
            "agent": None,
            "model": None,
        }
        assert entry["result"] == {"status": "unknown"}

    def test_non_skill_tool_is_ignored(self) -> None:
        assert build_fire_event(_payload(tool_name="Bash")) is None

    def test_no_karpathy_flags_on_fire_events(self) -> None:
        """Residue of the retired judgment layer must not spread."""
        entry = build_fire_event(_payload())
        assert entry is not None
        assert "karpathy_flags" not in entry
        assert "karpathy_flags" not in entry["payload"]

    def test_unrecognised_input_is_preserved_not_guessed(self) -> None:
        entry = build_fire_event(_payload(tool_input={"weird": "shape"}))
        assert entry is not None
        assert entry["payload"]["skill"] is None
        assert entry["payload"]["unrecognised_input"] == {"weird": "shape"}

    def test_recognised_input_carries_no_evidence_field(self) -> None:
        entry = build_fire_event(_payload())
        assert entry is not None
        assert "unrecognised_input" not in entry["payload"]

    def test_outcome_signal_can_be_recorded(self) -> None:
        """B2: a fire may carry a human outcome label; unknown stays the default."""
        entry = build_fire_event(_payload(), result_status="used")
        assert entry is not None
        assert entry["result"] == {"status": "used"}

    def test_misfire_outcome_allowed(self) -> None:
        entry = build_fire_event(_payload(), result_status="misfire")
        assert entry is not None
        assert entry["result"] == {"status": "misfire"}

    def test_default_outcome_stays_unknown(self) -> None:
        entry = build_fire_event(_payload())
        assert entry is not None
        assert entry["result"] == {"status": "unknown"}

    def test_invalid_outcome_raises(self) -> None:
        with pytest.raises(ValueError, match="result_status"):
            build_fire_event(_payload(), result_status="maybe")


class TestHandle:
    def test_appends_one_line(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        handle(json.dumps(_payload()), log)
        (line,) = log.read_text().splitlines()
        assert json.loads(line)["payload"]["skill"] == "council"

    def test_appends_rather_than_overwrites(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        log.write_text('{"pre": "existing"}\n')
        handle(json.dumps(_payload()), log)
        lines = log.read_text().splitlines()
        assert len(lines) == 2
        assert json.loads(lines[0]) == {"pre": "existing"}

    def test_creates_missing_parent_directories(self, tmp_path: Path) -> None:
        log = tmp_path / "deep" / "nested" / "usage.jsonl"
        handle(json.dumps(_payload()), log)
        assert log.is_file()

    def test_non_skill_writes_nothing(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        handle(json.dumps(_payload(tool_name="Read")), log)
        assert not log.exists()

    def test_malformed_json_writes_nothing(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        assert handle("{not json", log) is None
        assert not log.exists()

    def test_json_that_is_not_an_object_writes_nothing(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        assert handle("[1, 2, 3]", log) is None
        assert not log.exists()


class TestAppendEvent:
    def test_writes_valid_jsonl(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        append_event({"a": 1}, log)
        append_event({"b": 2}, log)
        assert [json.loads(x) for x in log.read_text().splitlines()] == [
            {"a": 1},
            {"b": 2},
        ]


class TestCLI:
    def test_never_raises_without_a_log_path(self, monkeypatch, capsys) -> None:
        """A telemetry hook must not be able to break the operator's session."""
        monkeypatch.delenv("SKILLS_LOG_PATH", raising=False)
        main([])
        assert "no --log-path" in capsys.readouterr().err

    def test_reads_stdin_and_logs(self, tmp_path: Path, monkeypatch, capsys) -> None:
        import io

        log = tmp_path / "usage.jsonl"
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_payload())))
        main(["--log-path", str(log)])
        line = json.loads(log.read_text().splitlines()[0])
        assert line["payload"]["skill"] == "council"

    def test_garbage_stdin_exits_cleanly(self, tmp_path: Path, monkeypatch) -> None:
        import io

        log = tmp_path / "usage.jsonl"
        monkeypatch.setattr("sys.stdin", io.StringIO("garbage"))
        main(["--log-path", str(log)])  # must not raise
        assert not log.exists()
