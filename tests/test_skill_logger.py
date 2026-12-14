"""Tests for src/skill_logger.py"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.skill_logger import RESULT_CHOICES, _build_parser, log_skill_usage, main
from src.telemetry import content_sha256, is_canonical_event


class TestLogSkillUsage:
    def test_appends_one_line(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        log_skill_usage(
            "python-testing",
            "write tests",
            "5 tests written",
            result="success",
            log_path=log_path,
        )
        lines = log_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1

    def test_appends_multiple_lines(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        for _ in range(3):
            log_skill_usage(
                "python-testing",
                "in",
                "out",
                result="success",
                log_path=log_path,
            )
        lines = log_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 3

    def test_creates_parent_dirs(self, tmp_path: Path) -> None:
        log_path = tmp_path / "a" / "b" / "usage.jsonl"
        log_skill_usage("s", "in", "out", result="success", log_path=log_path)
        assert log_path.exists()

    def test_canonical_envelope_with_payload(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage(
            "s",
            "in text",
            "out text",
            result="success",
            session_id="sess-9",
            log_path=log_path,
        )
        assert is_canonical_event(entry)
        assert entry["event_type"] == "skill_run"
        assert entry["session_id"] == "sess-9"
        assert entry["result"] == {"status": "success"}

    def test_actor_is_not_hardcoded(self, tmp_path: Path) -> None:
        """M06/TD14: the actor must be a fact, not a guessed harness name."""
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage("s", "in", "out", result="success", log_path=log_path)
        assert entry["actor"]["runtime"] is None
        assert entry["actor"]["agent"] is None
        assert entry["actor"]["model"] is None

    def test_actor_flows_through_when_given(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage(
            "s",
            "in",
            "out",
            result="success",
            runtime="ollama",
            agent="local-loop",
            model="qwen3:8b",
            log_path=log_path,
        )
        assert entry["actor"] == {
            "runtime": "ollama",
            "agent": "local-loop",
            "model": "qwen3:8b",
        }

    def test_content_is_hashed_not_verbatim(self, tmp_path: Path) -> None:
        """Privacy rule: no prompt/completion content in the log, ever."""
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage(
            "s",
            "secret input words",
            "secret output words",
            result="success",
            log_path=log_path,
        )
        payload = entry["payload"]
        assert payload["input_sha256"] == content_sha256("secret input words")
        assert payload["output_sha256"] == content_sha256("secret output words")
        assert payload["input_bytes"] == len(b"secret input words")
        assert payload["output_bytes"] == len(b"secret output words")
        raw = log_path.read_text(encoding="utf-8")
        assert "secret input words" not in raw
        assert "secret output words" not in raw
        assert '"skill": "s"' in raw  # the name is metadata, not content

    def test_no_karpathy_flags_residue(self, tmp_path: Path) -> None:
        """Residue of the retired judgment layer must not spread."""
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage("s", "in", "out", result="success", log_path=log_path)
        assert "karpathy_flags" not in entry
        assert "karpathy_flags" not in entry["payload"]

    def test_timestamp_utc_iso_format(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage("s", "in", "out", result="success", log_path=log_path)
        ts = entry["timestamp"]
        assert ts.endswith("Z"), f"expected Z suffix, got {ts!r}"
        assert "T" in ts

    def test_context_defaults_to_null(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage("s", "in", "out", result="success", log_path=log_path)
        assert entry["payload"]["context"] is None

    def test_context_set_when_provided(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage(
            "s", "in", "out", context="extra", result="success", log_path=log_path
        )
        assert entry["payload"]["context"] == "extra"

    def test_session_id_defaults_to_none(self, tmp_path: Path) -> None:
        """Manual capture has no harness nearby; absent id stays a fact."""
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage("s", "in", "out", result="success", log_path=log_path)
        assert entry["session_id"] is None

    def test_invalid_result_raises(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        with pytest.raises(ValueError, match="result must be one of"):
            log_skill_usage("s", "in", "out", result="bad", log_path=log_path)

    def test_returns_entry_dict(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage("s", "in", "out", result="partial", log_path=log_path)
        assert isinstance(entry, dict)
        assert entry["result"] == {"status": "partial"}

    def test_utf8_hashes_are_stable(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        entry = log_skill_usage(
            "skill-n", "entrada", "salida emoji 🚀", result="success", log_path=log_path
        )
        payload = entry["payload"]
        assert payload["output_sha256"] == content_sha256("salida emoji 🚀")
        assert payload["output_bytes"] == len("salida emoji 🚀".encode("utf-8"))


class TestMain:
    def test_prints_json_entry(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        log_path = tmp_path / "usage.jsonl"
        main(
            [
                "--skill",
                "python-testing",
                "--input",
                "write tests",
                "--output",
                "done",
                "--result",
                "success",
                "--log-path",
                str(log_path),
            ]
        )
        out = capsys.readouterr().out
        entry = json.loads(out.strip())
        assert entry["payload"]["skill"] == "python-testing"
        assert entry["result"] == {"status": "success"}

    def test_session_id_flag(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        log_path = tmp_path / "usage.jsonl"
        main(
            [
                "--skill",
                "s",
                "--input",
                "in",
                "--output",
                "out",
                "--session-id",
                "sess-cli-1",
                "--result",
                "success",
                "--log-path",
                str(log_path),
            ]
        )
        entry = json.loads(log_path.read_text(encoding="utf-8").strip())
        assert entry["session_id"] == "sess-cli-1"

    def test_log_path_help_names_canonical_log(self) -> None:
        help_text = _build_parser().format_help()
        assert "30_Skills/usage.jsonl" in help_text
        assert "U4 envelope" in help_text

    def test_uses_env_log_path(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        log_path = tmp_path / "usage.jsonl"
        monkeypatch.setenv("SKILLS_LOG_PATH", str(log_path))
        main(
            [
                "--skill",
                "s",
                "--input",
                "in",
                "--output",
                "out",
                "--result",
                "failure",
            ]
        )
        assert log_path.exists()

    def test_missing_log_path_exits_1(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SKILLS_LOG_PATH", raising=False)
        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "--skill",
                    "s",
                    "--input",
                    "in",
                    "--output",
                    "out",
                    "--result",
                    "success",
                ]
            )
        assert exc_info.value.code == 1

    def test_invalid_result_choice_exits(self, tmp_path: Path) -> None:
        log_path = tmp_path / "usage.jsonl"
        with pytest.raises(SystemExit):
            main(
                [
                    "--skill",
                    "s",
                    "--input",
                    "in",
                    "--output",
                    "out",
                    "--result",
                    "oops",
                    "--log-path",
                    str(log_path),
                ]
            )

    def test_context_flag(self, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
        log_path = tmp_path / "usage.jsonl"
        main(
            [
                "--skill",
                "s",
                "--input",
                "in",
                "--output",
                "out",
                "--context",
                "some context",
                "--result",
                "success",
                "--log-path",
                str(log_path),
            ]
        )
        out = capsys.readouterr().out
        entry = json.loads(out.strip())
        assert entry["payload"]["context"] == "some context"

    def test_actor_flags(self, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
        log_path = tmp_path / "usage.jsonl"
        main(
            [
                "--skill",
                "s",
                "--input",
                "in",
                "--output",
                "out",
                "--result",
                "success",
                "--runtime",
                "ollama",
                "--agent",
                "local-loop",
                "--model",
                "qwen3:8b",
                "--log-path",
                str(log_path),
            ]
        )
        out = capsys.readouterr().out
        entry = json.loads(out.strip())
        assert entry["actor"] == {
            "runtime": "ollama",
            "agent": "local-loop",
            "model": "qwen3:8b",
        }

    def test_runtime_defaults_from_descriptor(
        self, tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch
    ) -> None:
        from src import workspace

        log_path = tmp_path / "usage.jsonl"
        descriptor = tmp_path / workspace.DESCRIPTOR_RELATIVE_PATH
        descriptor.parent.mkdir(parents=True, exist_ok=True)
        descriptor.write_text("defaults:\n  runtime: ollama\n", encoding="utf-8")
        monkeypatch.setattr(workspace, "_core_root", lambda: tmp_path)
        main(
            [
                "--skill",
                "s",
                "--input",
                "in",
                "--output",
                "out",
                "--result",
                "success",
                "--log-path",
                str(log_path),
            ]
        )
        out = capsys.readouterr().out
        entry = json.loads(out.strip())
        assert entry["actor"]["runtime"] == "ollama"
