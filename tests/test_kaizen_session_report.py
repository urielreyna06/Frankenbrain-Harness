"""U-SR-01: Kaizen Session Report CLI tests.

Covers src/kaizen_session_report.py. Fixtures are canonical-envelope events
built with src.telemetry.build_event and written as small JSONL files in
tmp_path. The real /tmp telemetry file is never read.
"""

import json
from pathlib import Path

from src import kaizen_session_report as ksr
from src.telemetry import build_event


def _write_jsonl(path: Path, events: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def _started(session_id: str, run_id: str, ts: str) -> dict:
    return build_event(
        "session_started", session_id=session_id, run_id=run_id, timestamp=ts
    )


def _finished(session_id: str, run_id: str, ts: str, status: str = "success") -> dict:
    return build_event(
        "session_finished",
        session_id=session_id,
        run_id=run_id,
        timestamp=ts,
        result_status=status,
    )


def test_summarize_groups_by_session():
    events = [
        _started("s1", "r1", "2026-08-07T10:00:00.000Z"),
        _finished("s1", "r1", "2026-08-07T10:00:05.000Z"),
        _started("s2", "r2", "2026-08-07T11:00:00.000Z"),
    ]
    summaries = ksr.summarize_events(events)
    assert [s.session_id for s in summaries] == ["s1", "s2"]


def test_duration_and_status_are_derived():
    events = [
        _started("s1", "r1", "2026-08-07T10:00:00.000Z"),
        _finished("s1", "r1", "2026-08-07T10:00:05.000Z"),
    ]
    (s,) = ksr.summarize_events(events)
    assert s.duration_seconds == 5.0
    assert s.status == "success"
    assert s.event_count == 2


def test_error_status_is_reported():
    events = [
        _started("s1", "r1", "2026-08-07T10:00:00.000Z"),
        _finished("s1", "r1", "2026-08-07T10:00:01.000Z", status="error"),
    ]
    (s,) = ksr.summarize_events(events)
    assert s.status == "error"


def test_filter_session_id():
    events = [
        _started("s1", "r1", "2026-08-07T10:00:00.000Z"),
        _finished("s1", "r1", "2026-08-07T10:00:05.000Z"),
        _started("s2", "r2", "2026-08-07T11:00:00.000Z"),
    ]
    only = ksr.summarize_events(events, session_id="s2")
    assert [s.session_id for s in only] == ["s2"]
    assert ksr.summarize_events(events, session_id="nope") == []


def test_cli_outputs_report(tmp_path, capsys):
    path = _write_jsonl(
        tmp_path / "t.jsonl",
        [
            _started("s1", "r1", "2026-08-07T10:00:00.000Z"),
            _finished("s1", "r1", "2026-08-07T10:00:05.000Z"),
        ],
    )
    code = ksr.run_from_args(["--telemetry-path", str(path)])
    captured = capsys.readouterr()
    assert code == 0
    assert "s1" in captured.out
    assert "success" in captured.out
    assert "duration_seconds" in captured.out


def test_missing_telemetry_file_exits_nonzero(tmp_path, capsys):
    code = ksr.run_from_args(["--telemetry-path", str(tmp_path / "nope.jsonl")])
    captured = capsys.readouterr()
    assert code != 0
    assert "not found" in captured.err


def test_no_events_for_requested_session_exits_nonzero(tmp_path, capsys):
    path = _write_jsonl(
        tmp_path / "t.jsonl",
        [_started("s1", "r1", "2026-08-07T10:00:00.000Z")],
    )
    code = ksr.run_from_args(["--telemetry-path", str(path), "--session-id", "ghost"])
    captured = capsys.readouterr()
    assert code != 0
    assert "ghost" in captured.err


def test_corrupt_line_warns_but_report_still_emitted(tmp_path, capsys):
    path = _write_jsonl(
        tmp_path / "t.jsonl",
        [_started("s1", "r1", "2026-08-07T10:00:00.000Z")],
    )
    with path.open("a", encoding="utf-8") as fh:
        fh.write("not-json{{{\n")
    code = ksr.run_from_args(["--telemetry-path", str(path)])
    captured = capsys.readouterr()
    assert code == 0
    assert "s1" in captured.out
    assert "invalid" in captured.err
