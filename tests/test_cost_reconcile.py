"""Tests for src/cost_reconcile.py.

The audit (H04 / TD04) found that summing ``estimated_cost_usd`` over the raw
file overstates spend when rows are cumulative snapshots, and that rows with
``model=unknown`` / ``session_id=default`` must not be folded into a zero-cost
bucket. These tests pin the verifiable reading: dedup by record identity (not
by equal amount), unknown != zero, both delta and snapshot interpretations
reported, and no bill claimed without a provider source.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.cost_reconcile import (
    classify,
    deduplicate,
    format_report,
    main,
    read_records,
    summarize,
)

REAL_ROW = {
    "timestamp": "2026-08-05T05:42:22.225Z",
    "session_id": "fc948d6d-7da4-4d20-8098-e1d20b579e76",
    "transcript_path": "/home/example/.claude-work/projects/-home-example/fc948d6d.jsonl",
    "model": "claude-sonnet-5",
    "input_tokens": 5318,
    "output_tokens": 37573,
    "cache_write_tokens": 156004,
    "cache_read_tokens": 7269105,
    "estimated_cost_usd": 3.345295,
}


def _write(tmp_path: Path, rows: list[dict | str]) -> Path:
    path = tmp_path / "costs.jsonl"
    path.write_text(
        "\n".join(json.dumps(r) if isinstance(r, dict) else r for r in rows) + "\n",
        encoding="utf-8",
    )
    return path


# --- reading ---------------------------------------------------------------


def test_reads_real_shaped_rows(tmp_path):
    # Arrange
    path = _write(tmp_path, [REAL_ROW])

    # Act
    records, malformed = read_records(path)

    # Assert
    assert malformed == 0
    assert len(records) == 1
    record = records[0]
    assert record.timestamp == REAL_ROW["timestamp"]
    assert record.session_id == REAL_ROW["session_id"]
    assert record.model == "claude-sonnet-5"
    assert record.estimated_cost_usd == 3.345295
    assert record.cache_read_tokens == 7269105


def test_malformed_line_reported_not_dropped(tmp_path):
    # Arrange
    path = _write(tmp_path, [REAL_ROW, "not json", REAL_ROW])

    # Act
    records, malformed = read_records(path)

    # Assert
    assert malformed == 1
    assert len(records) == 2


# --- dedup -----------------------------------------------------------------


def test_dedup_by_identity_not_amount(tmp_path):
    # Arrange -- same amount, different record identity: NOT duplicates.
    row_a = dict(REAL_ROW, timestamp="2026-08-05T05:42:22.225Z")
    row_b = dict(REAL_ROW, timestamp="2026-08-05T05:44:26.548Z")
    path = _write(tmp_path, [row_a, row_b])

    # Act
    records, _ = read_records(path)
    unique, dropped = deduplicate(records)

    # Assert
    assert dropped == 0
    assert len(unique) == 2


def test_dedup_drops_exact_duplicate(tmp_path):
    # Arrange -- byte-identical record written twice.
    path = _write(tmp_path, [REAL_ROW, REAL_ROW])

    # Act
    records, _ = read_records(path)
    unique, dropped = deduplicate(records)

    # Assert
    assert dropped == 1
    assert len(unique) == 1


# --- classification --------------------------------------------------------


def test_unknown_model_is_not_zero():
    # Arrange
    from src.cost_reconcile import CostRecord

    unknown = CostRecord(
        timestamp="2026-04-20T21:38:06.918Z",
        session_id="default",
        model="unknown",
        estimated_cost_usd=0.0,
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
        transcript_path=None,
    )

    # Act / Assert
    assert classify(unknown) == "unknown"


def test_default_session_is_unknown():
    # Arrange -- real model but the literal default bucket: not attributable.
    from src.cost_reconcile import CostRecord

    record = CostRecord(
        timestamp="2026-04-20T21:38:06.918Z",
        session_id="default",
        model="claude-sonnet-5",
        estimated_cost_usd=0.0,
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
        transcript_path=None,
    )

    # Act / Assert
    assert classify(record) == "unknown"


def test_measured_and_zero_buckets():
    # Arrange
    from src.cost_reconcile import CostRecord

    measured = CostRecord(
        timestamp="2026-08-05T05:42:22.225Z",
        session_id="fc948d6d-7da4-4d20-8098-e1d20b579e76",
        model="claude-sonnet-5",
        estimated_cost_usd=3.345295,
        input_tokens=5318,
        output_tokens=37573,
        cache_read_tokens=7269105,
        cache_write_tokens=156004,
        transcript_path=None,
    )
    zero = CostRecord(
        timestamp="2026-08-05T05:42:22.225Z",
        session_id="fc948d6d-7da4-4d20-8098-e1d20b579e76",
        model="claude-sonnet-5",
        estimated_cost_usd=0.0,
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
        transcript_path=None,
    )

    # Act / Assert
    assert classify(measured) == "measured"
    assert classify(zero) == "zero"


# --- aggregation -----------------------------------------------------------


def test_unknown_rows_not_counted_as_zero(tmp_path):
    # Arrange -- one unknown row and one measured row.
    unknown = {
        "timestamp": "2026-04-20T21:38:06.918Z",
        "session_id": "default",
        "model": "unknown",
        "input_tokens": 0,
        "output_tokens": 0,
        "estimated_cost_usd": 0,
    }
    path = _write(tmp_path, [unknown, REAL_ROW])

    # Act
    records, _ = read_records(path)
    summary = summarize(records, source=str(path))

    # Assert
    assert summary.unknown_rows == 1
    assert summary.zero_rows == 0
    assert summary.measured_rows == 1


def test_snapshot_interpretation_lower_than_sum(tmp_path):
    # Arrange -- one session, strictly increasing rows (cumulative snapshots).
    rows = [
        dict(
            REAL_ROW, timestamp="2026-08-14T19:16:11.790Z", estimated_cost_usd=1.796483
        ),
        dict(
            REAL_ROW, timestamp="2026-08-14T19:18:39.810Z", estimated_cost_usd=2.081602
        ),
        dict(
            REAL_ROW, timestamp="2026-08-14T19:35:18.962Z", estimated_cost_usd=2.179181
        ),
    ]
    path = _write(tmp_path, rows)

    # Act
    records, _ = read_records(path)
    summary = summarize(records, source=str(path))

    # Assert
    assert summary.sum_estimated_usd == 6.057266
    assert summary.last_per_session_usd == 2.179181
    assert summary.monotonic is True


def test_non_monotonic_session_detected(tmp_path):
    # Arrange -- a decrease means the rows are not cumulative snapshots.
    rows = [
        dict(REAL_ROW, timestamp="2026-08-14T19:16:11.790Z", estimated_cost_usd=2.0),
        dict(REAL_ROW, timestamp="2026-08-14T19:18:39.810Z", estimated_cost_usd=1.5),
    ]
    path = _write(tmp_path, rows)

    # Act
    records, _ = read_records(path)
    summary = summarize(records, source=str(path))

    # Assert
    assert summary.monotonic is False


def test_last_per_session_sums_across_sessions(tmp_path):
    # Arrange -- two sessions, each with two increasing rows.
    rows = [
        dict(
            REAL_ROW,
            session_id="sess-a",
            timestamp="2026-08-14T19:16:11.790Z",
            estimated_cost_usd=1.0,
        ),
        dict(
            REAL_ROW,
            session_id="sess-a",
            timestamp="2026-08-14T19:18:39.810Z",
            estimated_cost_usd=2.0,
        ),
        dict(
            REAL_ROW,
            session_id="sess-b",
            timestamp="2026-08-14T19:16:11.790Z",
            estimated_cost_usd=3.0,
        ),
        dict(
            REAL_ROW,
            session_id="sess-b",
            timestamp="2026-08-14T19:18:39.810Z",
            estimated_cost_usd=4.0,
        ),
    ]
    path = _write(tmp_path, rows)

    # Act
    records, _ = read_records(path)
    summary = summarize(records, source=str(path))

    # Assert
    assert summary.sessions_with_cost == 2
    assert summary.sum_estimated_usd == 10.0
    assert summary.last_per_session_usd == 6.0


# --- report ----------------------------------------------------------------


def test_report_never_claims_bill(tmp_path):
    # Arrange
    path = _write(tmp_path, [REAL_ROW])
    records, _ = read_records(path)
    summary = summarize(records, source=str(path))

    # Act
    report = format_report(summary)

    # Assert
    assert "ESTIMATED" in report
    assert "not a bill" in report
    assert "factura" not in report.lower()
    assert "bill:" not in report.lower()


def test_report_documents_source(tmp_path):
    # Arrange
    path = _write(tmp_path, [REAL_ROW])
    records, _ = read_records(path)
    summary = summarize(records, source=str(path))

    # Act
    report = format_report(summary)

    # Assert
    assert str(path) in report


# --- CLI -------------------------------------------------------------------


def test_missing_file_fails(tmp_path, capsys):
    # Act
    code = main(["--path", str(tmp_path / "nope.jsonl")])

    # Assert
    assert code == 1
    assert "no cost file" in capsys.readouterr().err


def test_cli_prints_report(tmp_path, capsys):
    # Arrange
    path = _write(tmp_path, [REAL_ROW])

    # Act
    code = main(["--path", str(path)])

    # Assert
    out = capsys.readouterr().out
    assert code == 0
    assert str(path) in out
    assert "measured" in out
