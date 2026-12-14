"""Tests for src/telemetry.py -- canonical JSONL envelope (U4, contract 0.3).

The telemetry contract (``03_phase_0_telemetry_contract.txt``) requires events
that a non-Claude runtime (e.g. Ollama) can emit and a Claude Code session can
emit alike, without depending on any harness's proprietary transcript. Every
event carries the canonical envelope:

    schema_version, event_id, timestamp, session_id, run_id, actor{runtime,
    agent, model}, project, event_type, payload, result{status}

And two privacy rules: no full prompt/content by default (hash instead), and
no ``null`` passed off as zero.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.telemetry import (
    SCHEMA_VERSION,
    build_event,
    content_sha256,
    emit_event,
    emit_session_finished,
    emit_session_started,
    emit_vault_write_applied,
    emit_vault_write_rejected,
    parse_events,
)
from tests.fixtures_telemetry import CANONICAL_SKILL_RUN, LEGACY_FLAT_FIRE

REQUIRED_KEYS = {
    "schema_version",
    "event_id",
    "timestamp",
    "session_id",
    "run_id",
    "actor",
    "project",
    "event_type",
    "payload",
    "result",
}

ACTOR_KEYS = {"runtime", "agent", "model"}


def _log(tmp_path: Path) -> Path:
    return tmp_path / "telemetry" / "events.jsonl"


class TestEnvelope:
    def test_has_all_required_keys(self) -> None:
        event = build_event(event_type="session_started", session_id="sess_01")
        assert REQUIRED_KEYS <= set(event)

    def test_schema_version_is_constant(self) -> None:
        event = build_event(event_type="error")
        assert event["schema_version"] == SCHEMA_VERSION

    def test_event_id_is_prefixed_and_unique(self) -> None:
        a = build_event(event_type="error")
        b = build_event(event_type="error")
        assert a["event_id"].startswith("evt_")
        assert a["event_id"] != b["event_id"]

    def test_timestamp_is_utc_iso_with_z(self) -> None:
        event = build_event(event_type="error")
        assert event["timestamp"].endswith("Z")
        assert "T" in event["timestamp"]

    def test_actor_shape(self) -> None:
        event = build_event(
            event_type="error", runtime="ollama", agent="local-loop", model="qwen3:8b"
        )
        actor = event["actor"]
        assert ACTOR_KEYS <= set(actor)
        assert actor["runtime"] == "ollama"
        assert actor["agent"] == "local-loop"
        assert actor["model"] == "qwen3:8b"

    def test_result_status_defaults_to_success(self) -> None:
        event = build_event(event_type="session_started")
        assert event["result"] == {"status": "success"}

    def test_result_status_can_be_rejected(self) -> None:
        event = build_event(event_type="vault_write_rejected", result_status="rejected")
        assert event["result"] == {"status": "rejected"}

    def test_session_and_run_ids_flow_through(self) -> None:
        event = build_event(event_type="error", session_id="sess_9", run_id="run_9")
        assert event["session_id"] == "sess_9"
        assert event["run_id"] == "run_9"

    def test_payload_is_dict(self) -> None:
        event = build_event(event_type="error", payload={"error": "boom"})
        assert event["payload"] == {"error": "boom"}


class TestEmit:
    def test_appends_one_jsonl_line(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="sess_1")
        lines = log_path.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 1

    def test_line_is_valid_json_with_envelope(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="sess_1")
        entry = json.loads(log_path.read_text(encoding="utf-8").strip())
        assert REQUIRED_KEYS <= set(entry)

    def test_creates_parent_dirs(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="sess_1")
        assert log_path.exists()

    def test_returns_the_event_dict(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        returned = emit_event(
            log_path, event_type="session_started", session_id="sess_1"
        )
        assert returned["event_type"] == "session_started"
        assert returned["session_id"] == "sess_1"

    def test_appends_multiple_events(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="sess_1")
        emit_event(log_path, event_type="session_finished", session_id="sess_1")
        assert len(log_path.read_text(encoding="utf-8").splitlines()) == 2


class TestSessionEvents:
    def test_session_started(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_session_started(log_path, session_id="sess_x")
        entry = json.loads(log_path.read_text(encoding="utf-8").strip())
        assert entry["event_type"] == "session_started"
        assert entry["session_id"] == "sess_x"

    def test_session_finished(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_session_finished(log_path, session_id="sess_x")
        entry = json.loads(log_path.read_text(encoding="utf-8").strip())
        assert entry["event_type"] == "session_finished"


class TestErrorEvent:
    def test_error_event_carries_code_and_failed_status(self, tmp_path: Path) -> None:
        from src.telemetry import emit_error

        log_path = _log(tmp_path)
        emit_error(log_path, error="vault_moved", context={"reason": "stale"})
        entry = json.loads(log_path.read_text(encoding="utf-8").strip())
        assert entry["event_type"] == "error"
        assert entry["result"]["status"] == "failed"
        assert entry["payload"]["error"] == "vault_moved"
        assert entry["payload"]["context"] == {"reason": "stale"}

    def test_error_without_context(self, tmp_path: Path) -> None:
        from src.telemetry import emit_error

        log_path = _log(tmp_path)
        emit_error(log_path, error="boom")
        entry = json.loads(log_path.read_text(encoding="utf-8").strip())
        assert entry["payload"] == {"error": "boom"}


class TestVaultWriteEvents:
    def test_applied_hashes_content_not_full_text(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        content = "do not store me verbatim"
        emit_vault_write_applied(
            log_path,
            path="00_System/session-pack.md",
            expected_head="abc123",
            actual_head="abc123",
            content=content,
        )
        entry = json.loads(log_path.read_text(encoding="utf-8").strip())
        payload = entry["payload"]
        assert payload["content_sha256"] == content_sha256(content)
        assert content not in json.dumps(entry)
        assert payload["bytes_written"] == len(content)
        assert payload["path"] == "00_System/session-pack.md"
        assert entry["event_type"] == "vault_write_applied"
        assert entry["result"]["status"] == "success"

    def test_rejected_carries_structured_reason(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_vault_write_rejected(
            log_path,
            path="00_System/session-pack.md",
            reason="stale_vault_revision",
            expected_head="abc123",
            actual_head="def456",
            retryable=True,
            requires_human_review=False,
        )
        entry = json.loads(log_path.read_text(encoding="utf-8").strip())
        payload = entry["payload"]
        assert payload["reason"] == "stale_vault_revision"
        assert payload["expected_head"] == "abc123"
        assert payload["actual_head"] == "def456"
        assert payload["retryable"] is True
        assert payload["requires_human_review"] is False
        assert entry["event_type"] == "vault_write_rejected"
        assert entry["result"]["status"] == "rejected"


class TestContentHash:
    def test_deterministic(self) -> None:
        assert content_sha256("a") == content_sha256("a")

    def test_differs_on_input_change(self) -> None:
        assert content_sha256("a") != content_sha256("b")

    def test_known_vector(self) -> None:
        import hashlib

        assert content_sha256("hello") == hashlib.sha256(b"hello").hexdigest()


class TestParse:
    def test_returns_events_in_order(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="sess_1")
        emit_event(log_path, event_type="error", session_id="sess_1")
        result = parse_events(log_path)
        assert [e["event_type"] for e in result.events] == [
            "session_started",
            "error",
        ]

    def test_counts_invalid_lines_separately(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="sess_1")
        log_path.write_text(
            log_path.read_text(encoding="utf-8") + "this is not json\n",
            encoding="utf-8",
        )
        result = parse_events(log_path)
        assert len(result.events) == 1
        assert result.invalid_lines == 1
        assert result.schema_errors == 0

    def test_counts_schema_violations_separately(self, tmp_path: Path) -> None:
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="sess_1")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"event_type": "no_envelope"}) + "\n")
        result = parse_events(log_path)
        assert len(result.events) == 1
        assert result.invalid_lines == 0
        assert result.schema_errors == 1

    def test_missing_file_yields_empty_result(self, tmp_path: Path) -> None:
        result = parse_events(tmp_path / "does-not-exist.jsonl")
        assert result.events == []
        assert result.invalid_lines == 0
        assert result.schema_errors == 0

    def test_tracks_schema_versions_seen(self, tmp_path: Path) -> None:
        """Esquema versionado (M06/TD14): a reader must say which schema it saw."""
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="sess_1")
        result = parse_events(log_path)
        assert result.schema_versions == {SCHEMA_VERSION}

    def test_schema_versions_empty_for_empty_file(self, tmp_path: Path) -> None:
        result = parse_events(tmp_path / "does-not-exist.jsonl")
        assert result.schema_versions == set()

    def test_mixed_real_formats_keep_legacy_apart(self, tmp_path: Path) -> None:
        """M06/TD14: a real telemetry file mixes canonical and legacy shapes.

        The canonical events are read; the legacy flat entries are reported as
        schema errors, not silently dropped and not passed off as canonical.
        """
        log_path = _log(tmp_path)
        emit_event(log_path, event_type="session_started", session_id="s1")
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(LEGACY_FLAT_FIRE) + "\n")
        result = parse_events(log_path)
        assert len(result.events) == 1
        assert result.events[0]["event_type"] == "session_started"
        assert result.schema_errors == 1
        assert result.schema_versions == {SCHEMA_VERSION}


class TestUpdateSessionPackWiring:
    def test_success_path_emits_applied(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from src.update_session_pack import update_session_pack

        vault = tmp_path / "vault"
        (vault / "20_Checkpoints").mkdir(parents=True)
        (vault / "20_Checkpoints" / "cp.md").write_text(
            "---\ntitle: A Checkpoint\ntype: checkpoint\n---\n\n# A\n", encoding="utf-8"
        )
        (vault / "00_System").mkdir(parents=True)
        (vault / "00_System" / "session-pack.md").write_text("old\n", encoding="utf-8")
        telemetry_path = tmp_path / "events.jsonl"

        update_session_pack(
            vault,
            "cp",
            ["- a"],
            ["1. q"],
            test_count=475,
            black_files=55,
            telemetry_path=telemetry_path,
        )

        result = parse_events(telemetry_path)
        assert [e["event_type"] for e in result.events] == ["vault_write_applied"]
        payload = result.events[0]["payload"]
        assert payload["path"] == "00_System/session-pack.md"
        assert payload["content_sha256"] == content_sha256(
            (vault / "00_System" / "session-pack.md").read_bytes().decode("utf-8")
        )

    def test_rejected_path_emits_rejected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import subprocess

        from src.update_session_pack import VaultMovedError, update_session_pack

        vault = tmp_path / "vault"
        (vault / "20_Checkpoints").mkdir(parents=True)
        (vault / "20_Checkpoints" / "cp.md").write_text(
            "---\ntitle: A Checkpoint\ntype: checkpoint\n---\n\n# A\n", encoding="utf-8"
        )
        (vault / "00_System").mkdir(parents=True)
        (vault / "00_System" / "session-pack.md").write_text("old\n", encoding="utf-8")
        for args in (
            ["git", "init", "-q", str(vault)],
            ["git", "-C", str(vault), "config", "user.email", "t@t"],
            ["git", "-C", str(vault), "config", "user.name", "t"],
            ["git", "-C", str(vault), "add", "-A"],
            ["git", "-C", str(vault), "commit", "-qm", "initial"],
        ):
            subprocess.run(args, check=True, capture_output=True)
        observed = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        (vault / "00_System" / "other.md").write_text("concurrent\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True
        )
        subprocess.run(
            ["git", "-C", str(vault), "commit", "-qm", "concurrent"],
            check=True,
            capture_output=True,
        )
        telemetry_path = tmp_path / "events.jsonl"

        with pytest.raises(VaultMovedError):
            update_session_pack(
                vault,
                "cp",
                ["- a"],
                ["1. q"],
                test_count=475,
                black_files=55,
                expect_head=observed,
                telemetry_path=telemetry_path,
            )

        result = parse_events(telemetry_path)
        assert [e["event_type"] for e in result.events] == ["vault_write_rejected"]
        payload = result.events[0]["payload"]
        assert payload["reason"] == "stale_vault_revision"
        assert payload["expected_head"] == observed
        assert payload["retryable"] is True
