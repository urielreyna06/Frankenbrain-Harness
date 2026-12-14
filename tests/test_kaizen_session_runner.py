"""U-KSR-01: Kaizen Session Runner tests.

Covers src/kaizen_session_runner.py. Telemetry capture and the B13 call are
stubbed via monkeypatch so the vault is never touched on disk.
"""

from pathlib import Path

from src import kaizen_session_runner as ksr


def _capture_events(monkeypatch):
    """Replace ksr.emit_event with a recorder; returns the event list."""
    events = []

    def fake_emit(
        log_path, event_type, *, payload=None, result_status="success", **envelope
    ):
        event = {
            "event_type": event_type,
            "result": {"status": result_status},
            "payload": payload or {},
            **envelope,
        }
        events.append(event)
        return event

    monkeypatch.setattr(ksr, "emit_event", fake_emit)
    return events


def _event(events, event_type):
    return next(e for e in events if e["event_type"] == event_type)


def test_session_runner_emits_started_and_finished_on_success(monkeypatch):
    events = _capture_events(monkeypatch)

    def fake_update_session_pack(*args, **kwargs):
        return None

    monkeypatch.setattr(ksr, "_update_session_pack", fake_update_session_pack)

    code = ksr.run(
        session_id="ses-1",
        run_id="run-1",
        vault=Path("/tmp/not-a-vault"),
        update_session_pack=True,
        dry_run=False,
        telemetry_path=Path("/tmp/telemetry.jsonl"),
        checkpoint_name="2026-08-07_fase-0-cerrada",
        test_count=512,
    )

    assert code == 0
    types = [e["event_type"] for e in events]
    assert "session_started" in types
    assert "session_finished" in types
    assert types.index("session_started") < types.index("session_finished")

    started = _event(events, "session_started")
    finished = _event(events, "session_finished")
    assert started["session_id"] == finished["session_id"] == "ses-1"
    assert started["run_id"] == finished["run_id"] == "run-1"
    assert finished["result"]["status"] == "success"


def test_session_runner_sets_error_status_on_b13_failure(monkeypatch):
    events = _capture_events(monkeypatch)

    def failing_update(*args, **kwargs):
        raise ksr.VaultMovedError(
            "exp-head",
            "act-head",
            reason="stale_vault_revision",
            retryable=True,
            requires_human_review=False,
        )

    monkeypatch.setattr(ksr, "_update_session_pack", failing_update)

    code = ksr.run(
        session_id="ses-1",
        run_id="run-1",
        vault=Path("/tmp/not-a-vault"),
        update_session_pack=True,
        dry_run=False,
        telemetry_path=Path("/tmp/telemetry.jsonl"),
        checkpoint_name="2026-08-07_fase-0-cerrada",
        test_count=512,
    )

    assert code != 0
    finished = _event(events, "session_finished")
    assert finished["result"]["status"] == "error"
    payload = finished["payload"]
    assert payload["error"] == "vault_moved"
    assert payload["reason"] == "stale_vault_revision"
    assert payload["expected_head"] == "exp-head"
    assert payload["actual_head"] == "act-head"


def test_session_runner_respects_dry_run_flag(monkeypatch):
    events = _capture_events(monkeypatch)
    calls = []

    def fake_update_session_pack(*args, **kwargs):
        calls.append(args)
        return None

    monkeypatch.setattr(ksr, "_update_session_pack", fake_update_session_pack)

    code = ksr.run(
        session_id="ses-1",
        run_id="run-1",
        vault=Path("/tmp/not-a-vault"),
        update_session_pack=True,
        dry_run=True,
        telemetry_path=Path("/tmp/telemetry.jsonl"),
        checkpoint_name="2026-08-07_fase-0-cerrada",
        test_count=512,
    )

    assert code == 0
    assert calls == []
    assert any(e["event_type"] == "session_started" for e in events)
    assert any(e["event_type"] == "session_finished" for e in events)


def test_session_runner_calls_b13_only_when_requested(monkeypatch):
    events = _capture_events(monkeypatch)
    calls = []

    def fake_update_session_pack(*args, **kwargs):
        calls.append(args)
        return None

    monkeypatch.setattr(ksr, "_update_session_pack", fake_update_session_pack)

    code = ksr.run(
        session_id="ses-1",
        run_id="run-1",
        vault=Path("/tmp/not-a-vault"),
        update_session_pack=True,
        dry_run=False,
        telemetry_path=Path("/tmp/telemetry.jsonl"),
        checkpoint_name="2026-08-07_fase-0-cerrada",
        test_count=512,
    )

    assert code == 0
    assert len(calls) == 1
    assert any(e["event_type"] == "vault_write_proposed" for e in events)


def test_session_runner_skips_b13_when_flag_omitted(monkeypatch):
    events = _capture_events(monkeypatch)
    calls = []

    def fake_update_session_pack(*args, **kwargs):
        calls.append(args)
        return None

    monkeypatch.setattr(ksr, "_update_session_pack", fake_update_session_pack)

    code = ksr.run(
        session_id="ses-1",
        run_id="run-1",
        vault=Path("/tmp/not-a-vault"),
        update_session_pack=False,
        dry_run=False,
        telemetry_path=Path("/tmp/telemetry.jsonl"),
    )

    assert code == 0
    assert calls == []
    finished = _event(events, "session_finished")
    assert finished["result"]["status"] == "success"


def test_session_runner_forwards_ids_to_b13(monkeypatch):
    events = _capture_events(monkeypatch)
    kwargs_calls = []

    def fake_update_session_pack(*args, **kwargs):
        kwargs_calls.append(kwargs)
        return None

    monkeypatch.setattr(ksr, "_update_session_pack", fake_update_session_pack)

    code = ksr.run(
        session_id="ses-1",
        run_id="run-1",
        vault=Path("/tmp/not-a-vault"),
        update_session_pack=True,
        dry_run=False,
        telemetry_path=Path("/tmp/telemetry.jsonl"),
        checkpoint_name="2026-08-07_fase-0-cerrada",
        test_count=512,
    )

    assert code == 0
    assert kwargs_calls[0]["session_id"] == "ses-1"
    assert kwargs_calls[0]["run_id"] == "run-1"
