"""Tests for src/weekly_review.py -- the T25 manual weekly review composer.

The composer must NOT re-implement any instrument. It composes the existing
ones (status, session_report, vault_links, usage_report, lesson_memory) into a
single manual report that carries units, evidence, and next actions. It is a
manual command: no cron, no unattended agent, and it never writes anything.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.weekly_review import compose, main


def _transcript(path: Path, ts: str = "2026-09-13T10:00:00Z") -> None:
    path.write_text(
        json.dumps(
            {
                "type": "assistant",
                "timestamp": ts,
                "session_id": path.stem,
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "s1",
                            "name": "Skill",
                            "input": {"skill": "code-tour"},
                        }
                    ]
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _usage_log(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "timestamp": "2026-09-13T10:00:00Z",
                "skill": "code-tour",
                "session_id": "abc123",
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _lesson_store(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "records": [
                    {
                        "id": "obs-docs-b6",
                        "stage": "observation",
                        "status": "active",
                        "parent_id": None,
                        "source": "00_System/backlog.md B6",
                        "timestamp": "2026-08-04T00:00:00.000Z",
                        "task_type": "documentation",
                        "actor": "claude-code",
                        "capability": "docs",
                        "evidence_refs": ["00_System/backlog.md B6"],
                        "body": "Skill(/docs) fired on a request to write a document.",
                        "operator_decision": None,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _vault_note(vault: Path, rel: str, text: str) -> None:
    note = vault / rel
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(text, encoding="utf-8")


@pytest.fixture
def inputs(tmp_path: Path) -> dict[str, Path]:
    transcripts = tmp_path / "transcripts"
    transcripts.mkdir()
    _transcript(transcripts / "abc123.jsonl")

    vault = tmp_path / "vault"
    _vault_note(
        vault, "00_System/session-pack.md", "Latest checkpoint: [[2026-09-12-b15]]"
    )
    _vault_note(vault, "20_Checkpoints/2026-09-12-b15.md", "checkpoint note")

    usage_log = tmp_path / "usage.jsonl"
    _usage_log(usage_log)

    lesson_store = tmp_path / "lesson-memory.json"
    _lesson_store(lesson_store)

    return {
        "transcripts": transcripts,
        "vault": vault,
        "usage_log": usage_log,
        "lesson_store": lesson_store,
    }


def test_compose_returns_report_with_all_sections(inputs: dict[str, Path]) -> None:
    report = compose(**inputs)

    assert "ESTADO" in report
    assert "SESIONES" in report
    assert "VAULT" in report
    assert "USO" in report
    assert "LECCIONES" in report
    assert "PROXIMAS ACCIONES" in report


def test_compose_carries_units_and_evidence(inputs: dict[str, Path]) -> None:
    report = compose(**inputs)

    assert "session(s)" in report
    assert "record(s)" in report
    assert "skill fire(s)" in report
    assert "note(s)" in report
    assert "Lesson store" in report


def test_compose_reports_broken_links_as_next_action(inputs: dict[str, Path]) -> None:
    _vault_note(
        inputs["vault"],
        "10_Specs/arquitectura/2026-09-13-t25.md",
        "See [[missing-note]].",
    )
    report = compose(**inputs)

    assert "missing-note" in report
    assert "PROXIMAS ACCIONES" in report


def test_compose_reports_stale_checkpoint_pointer(inputs: dict[str, Path]) -> None:
    _vault_note(inputs["vault"], "20_Checkpoints/2026-09-13-b16.md", "newer")
    report = compose(**inputs)

    assert "2026-09-12-b15" in report
    assert "2026-09-13-b16" in report


def test_compose_reports_failing_check_remedy(inputs: dict[str, Path]) -> None:
    report = compose(**inputs)

    assert "git -C" in report


def test_compose_empty_transcripts_is_not_evidence(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    inputs = {
        "transcripts": empty,
        "vault": tmp_path / "vault",
        "usage_log": tmp_path / "usage.jsonl",
        "lesson_store": tmp_path / "lesson-memory.json",
    }
    report = compose(**inputs)

    assert "NOT evidence" in report


def test_main_returns_zero(inputs: dict[str, Path]) -> None:
    code = main(
        [
            "--transcripts",
            str(inputs["transcripts"]),
            "--vault",
            str(inputs["vault"]),
            "--usage-log",
            str(inputs["usage_log"]),
            "--lesson-store",
            str(inputs["lesson_store"]),
        ]
    )
    assert code == 0
