"""Tests for per-call session telemetry.

``sessions`` does not open a second log. It emits into the canonical U4
envelope through ``src.telemetry``, so ``usage_report`` and everything else
already built on that log keep working unchanged.

The load-bearing field is ``served_model`` next to ``requested_model``: routes
are fallback chains, so knowing *which* head actually answered is what later
lets the chains be reordered from data instead of intuition.
"""

import json

import pytest

from src.mi_orquestador.routes import TaskKind, route_for
from src.mi_orquestador.sessions import SessionRecorder


def _events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_record_request_appends_one_canonical_event(tmp_path):
    # Arrange
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_request(TaskKind.RESUMEN)

    # Assert
    events = _events(log)
    assert len(events) == 1
    assert events[0]["event_type"] == "model_request"
    assert events[0]["schema_version"] == "1.0"


def test_the_request_event_names_the_whole_chain(tmp_path):
    # Arrange -- the chain is the decision; recording only the head would hide
    # what the fallback had available to it.
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_request(TaskKind.PLANIFICACION)

    # Assert
    payload = _events(log)[0]["payload"]
    assert payload["model_chain"] == list(route_for(TaskKind.PLANIFICACION).models)


def test_a_response_from_the_head_is_not_flagged_as_fallback(tmp_path):
    # Arrange
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_response(
        TaskKind.RESUMEN,
        requested_model="a/b:free",
        served_model="a/b:free",
        prompt_tokens=10,
        completion_tokens=20,
        latency_s=1.5,
    )

    # Assert
    assert _events(log)[0]["payload"]["fallback_used"] is False


def test_a_response_from_a_different_model_is_flagged_as_fallback(tmp_path):
    # Arrange -- this is what happened on the first real planning call.
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_response(
        TaskKind.PLANIFICACION,
        requested_model="nvidia/nemotron-3-ultra-550b-a55b:free",
        served_model="minimax/minimax-m3:free",
        prompt_tokens=175,
        completion_tokens=45,
        latency_s=25.35,
    )

    # Assert
    payload = _events(log)[0]["payload"]
    assert payload["fallback_used"] is True
    assert payload["served_model"] == "minimax/minimax-m3:free"


def test_the_served_model_lands_in_the_actor_envelope(tmp_path):
    # Arrange -- actor.model must be what answered, not what was asked for,
    # or every downstream report attributes the work to the wrong model.
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_response(
        TaskKind.RESUMEN,
        requested_model="a/b:free",
        served_model="c/d:free",
        prompt_tokens=1,
        completion_tokens=1,
        latency_s=0.1,
    )

    # Assert
    assert _events(log)[0]["actor"]["model"] == "c/d:free"


def test_a_free_model_records_zero_cost(tmp_path):
    # Arrange
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_response(
        TaskKind.RESUMEN,
        requested_model="a/b:free",
        served_model="a/b:free",
        prompt_tokens=100,
        completion_tokens=100,
        latency_s=1.0,
    )

    # Assert -- recorded rather than omitted, so the day a paid model appears
    # the field is already there to compare against.
    assert _events(log)[0]["payload"]["cost_usd"] == 0.0


def test_a_failure_is_recorded_with_failure_status(tmp_path):
    # Arrange
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_failure(TaskKind.CODIGO, error=RuntimeError("upstream is down"))

    # Assert
    event = _events(log)[0]
    assert event["result"]["status"] == "failure"
    assert event["payload"]["error_type"] == "RuntimeError"
    assert "upstream is down" in event["payload"]["error"]


def test_the_session_id_is_stable_across_calls(tmp_path):
    # Arrange -- a session whose id changes per event cannot be grouped.
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_request(TaskKind.RESUMEN)
    recorder.record_failure(TaskKind.RESUMEN, error=ValueError("x"))

    # Assert
    ids = {event["session_id"] for event in _events(log)}
    assert len(ids) == 1


def test_totals_accumulate_across_responses(tmp_path):
    # Arrange
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    for _ in range(3):
        recorder.record_response(
            TaskKind.RESUMEN,
            requested_model="a/b:free",
            served_model="a/b:free",
            prompt_tokens=10,
            completion_tokens=5,
            latency_s=1.0,
        )

    # Assert
    assert recorder.totals == {
        "calls": 3,
        "prompt_tokens": 30,
        "completion_tokens": 15,
        "fallbacks": 0,
    }


def test_totals_count_fallbacks(tmp_path):
    # Arrange
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_response(
        TaskKind.RESUMEN,
        requested_model="a/b:free",
        served_model="c/d:free",
        prompt_tokens=1,
        completion_tokens=1,
        latency_s=0.1,
    )

    # Assert
    assert recorder.totals["fallbacks"] == 1


def test_the_runtime_is_named_in_the_actor_envelope(tmp_path):
    # Arrange -- distinguishes these events from ollama_bridge's in one log.
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_request(TaskKind.RESUMEN)

    # Assert
    assert _events(log)[0]["actor"]["runtime"] == "mi_orquestador"


def test_the_task_kind_is_recorded_on_every_event(tmp_path):
    # Arrange -- routing cannot be evaluated without it.
    log = tmp_path / "telemetry.jsonl"
    recorder = SessionRecorder(log_path=log)

    # Act
    recorder.record_request(TaskKind.REVISION)
    recorder.record_response(
        TaskKind.REVISION,
        requested_model="a/b:free",
        served_model="a/b:free",
        prompt_tokens=1,
        completion_tokens=1,
        latency_s=0.1,
    )
    recorder.record_failure(TaskKind.REVISION, error=ValueError("x"))

    # Assert
    assert all(e["payload"]["task_kind"] == "revision" for e in _events(log))


def test_record_response_rejects_a_non_task_kind(tmp_path):
    # Arrange
    recorder = SessionRecorder(log_path=tmp_path / "t.jsonl")

    # Act / Assert
    with pytest.raises(TypeError):
        recorder.record_request("resumen")
