"""Verifiable reading of Claude Code cost records.

The audit (H04 / TD04) found that ``~/.claude/metrics/costs.jsonl`` cannot be
summed naively: rows within a session grow monotonically, which is consistent
with *cumulative snapshots* rather than per-call deltas, and rows with
``model=unknown`` / ``session_id=default`` are unmeasurable, not free.

This module reads the file and reports an honest reading:

- **Source** is the file path itself; the producer is the Claude Code
  ``cost-tracker``, which estimates prices by model family and can write
  zeros/defaults/unknown when data is missing.
- **Dedup** is by record identity (timestamp, session, model, tokens, cost),
  never by equal amount -- two distinct records can cost the same.
- **unknown != zero**: unmeasurable rows are counted in their own bucket and
  never folded into the zero-cost bucket.
- **delta/snapshot**: both interpretations are reported. The naive sum assumes
  each row is a delta; ``last per session`` assumes cumulative snapshots. The
  monotonicity check says whether the file is *consistent with* snapshots, not
  that the producer confirmed it.
- **No bill**: without provider reconciliation, every figure is an estimate.
  The report says so explicitly.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

DEFAULT_PATH = Path.home() / ".claude" / "metrics" / "costs.jsonl"
"""Default source of cost records (Claude Code cost-tracker output)."""

_REQUIRED_FIELDS = (
    "timestamp",
    "session_id",
    "model",
    "estimated_cost_usd",
)


@dataclass(frozen=True)
class CostRecord:
    """One parsed row. Identity is the full field set, not the amount."""

    timestamp: str
    session_id: str
    model: str
    estimated_cost_usd: float
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    transcript_path: str | None

    @property
    def identity(self) -> tuple:
        """Record identity for dedup. Two rows with the same identity are the
        same record written twice; equal amounts are not identity."""
        return (
            self.timestamp,
            self.session_id,
            self.model,
            self.input_tokens,
            self.output_tokens,
            self.cache_read_tokens,
            self.cache_write_tokens,
            self.estimated_cost_usd,
            self.transcript_path,
        )


@dataclass(frozen=True)
class CostSummary:
    """Aggregated, honest reading of one cost file."""

    source: str
    total_rows: int
    malformed_rows: int
    duplicate_rows: int
    unknown_rows: int
    zero_rows: int
    measured_rows: int
    sessions_with_cost: int
    sum_estimated_usd: float
    last_per_session_usd: float
    monotonic: bool | None


def read_records(path: Path) -> tuple[list[CostRecord], int]:
    """Parse a JSONL cost file. Returns ``(records, malformed_count)``.

    Blank lines are ignored; a line that is not valid JSON or lacks the
    required fields is counted as malformed, never silently dropped.
    """
    records: list[CostRecord] = []
    malformed = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
        except json.JSONDecodeError:
            malformed += 1
            continue
        if not isinstance(raw, dict) or not all(k in raw for k in _REQUIRED_FIELDS):
            malformed += 1
            continue
        records.append(
            CostRecord(
                timestamp=str(raw["timestamp"]),
                session_id=str(raw["session_id"]),
                model=str(raw["model"]),
                estimated_cost_usd=float(raw["estimated_cost_usd"]),
                input_tokens=int(raw.get("input_tokens", 0)),
                output_tokens=int(raw.get("output_tokens", 0)),
                cache_read_tokens=int(raw.get("cache_read_tokens", 0)),
                cache_write_tokens=int(raw.get("cache_write_tokens", 0)),
                transcript_path=raw.get("transcript_path"),
            )
        )
    return records, malformed


def deduplicate(records: Sequence[CostRecord]) -> tuple[list[CostRecord], int]:
    """Drop exact duplicates by record identity. Returns ``(unique, dropped)``.

    First occurrence wins; order is preserved. Dedup is by identity, never by
    equal amount, so two distinct records that cost the same both survive.
    """
    unique: list[CostRecord] = []
    seen: set[tuple] = set()
    dropped = 0
    for record in records:
        key = record.identity
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        unique.append(record)
    return unique, dropped


def classify(record: CostRecord) -> str:
    """``"unknown"`` | ``"zero"`` | ``"measured"``.

    A row is unknown when the model or session cannot be attributed (the
    literal ``unknown`` / ``default`` buckets the producer writes when data is
    missing). Unknown is never zero: it is reported in its own bucket.
    """
    if record.model in ("", "unknown") or record.session_id in ("", "default"):
        return "unknown"
    if record.estimated_cost_usd > 0:
        return "measured"
    return "zero"


def summarize(
    records: Sequence[CostRecord],
    source: str,
    malformed_rows: int = 0,
) -> CostSummary:
    """Aggregate a deduplicated reading of ``records``.

    ``sum_estimated_usd`` assumes every row is a delta; ``last_per_session_usd``
    assumes rows are cumulative snapshots and keeps only the last measured row
    per session. ``monotonic`` is True when every session with repeated
    measured rows is non-decreasing by timestamp (consistent with snapshots),
    False when any session decreases, and None when no session qualifies.
    """
    unique, dropped = deduplicate(records)

    unknown = zero = measured = 0
    by_session: dict[str, list[CostRecord]] = {}
    for record in unique:
        kind = classify(record)
        if kind == "unknown":
            unknown += 1
        elif kind == "zero":
            zero += 1
        else:
            measured += 1
            by_session.setdefault(record.session_id, []).append(record)

    sum_estimated = sum(
        r.estimated_cost_usd for r in unique if classify(r) == "measured"
    )

    last_per_session = 0.0
    monotonic: bool | None = None
    for session_records in by_session.values():
        ordered = sorted(session_records, key=lambda r: r.timestamp)
        last_per_session += ordered[-1].estimated_cost_usd
        if len(ordered) >= 2:
            increasing = all(
                ordered[i].estimated_cost_usd >= ordered[i - 1].estimated_cost_usd
                for i in range(1, len(ordered))
            )
            if monotonic is None:
                monotonic = increasing
            elif not increasing:
                monotonic = False

    return CostSummary(
        source=source,
        total_rows=len(records),
        malformed_rows=malformed_rows,
        duplicate_rows=dropped,
        unknown_rows=unknown,
        zero_rows=zero,
        measured_rows=measured,
        sessions_with_cost=len(by_session),
        sum_estimated_usd=sum_estimated,
        last_per_session_usd=last_per_session,
        monotonic=monotonic,
    )


def _fmt(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def format_report(summary: CostSummary) -> str:
    """Render the reading. Never claims a bill without a provider source."""
    if summary.monotonic is True:
        monotonic = "yes (consistent with cumulative snapshots)"
    elif summary.monotonic is False:
        monotonic = "no (a session decreases; rows are not cumulative snapshots)"
    else:
        monotonic = "n-a (no session with repeated measured rows)"
    return "\n".join(
        [
            f"cost-reconcile: {summary.source}",
            (
                f"  rows: {summary.total_rows} total, {summary.malformed_rows} malformed, "
                f"{summary.duplicate_rows} duplicate, {summary.unknown_rows} unknown, "
                f"{summary.zero_rows} zero, {summary.measured_rows} measured"
            ),
            f"  sessions with measured cost: {summary.sessions_with_cost}",
            f"  sum estimated (delta interpretation): {_fmt(summary.sum_estimated_usd)} USD",
            (
                "  last per session (snapshot interpretation): "
                f"{_fmt(summary.last_per_session_usd)} USD"
            ),
            f"  monotonic within session: {monotonic}",
            (
                "  status: ESTIMATED, not a bill. Reconcile with the provider "
                "before treating any figure as spend."
            ),
        ]
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verifiable reading of Claude Code cost records."
    )
    parser.add_argument(
        "--path",
        default=str(DEFAULT_PATH),
        help="Path to the costs.jsonl file (default: ~/.claude/metrics/costs.jsonl).",
    )
    args = parser.parse_args(argv)

    path = Path(args.path).expanduser()
    if not path.is_file():
        print(f"cost-reconcile: no cost file at {path}", file=sys.stderr)
        return 1

    records, malformed = read_records(path)
    summary = summarize(records, source=str(path), malformed_rows=malformed)
    print(format_report(summary))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
