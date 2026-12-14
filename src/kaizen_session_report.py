"""U-SR-01: Kaizen Session Report CLI.

Reads the canonical telemetry JSONL emitted by ``kaizen_session_runner``
(src/telemetry.py envelope) and prints a per-session summary: started /
finished timestamps, duration, ``result.status``, and event counts. Read-only.

**Distinct from ``src/session_report.py`` (Fase 0):** that bridge reads Claude
Code skill-usage transcripts. This CLI reads the canonical session envelope
shared by any runtime.

Failure modes (SPEC U-SR-01):
- F1 telemetry file missing -> stderr + exit 1.
- F2 no events for the requested --session-id -> stderr + exit 1.
- F3 mixed sessions -> grouped per session_id (a block per session).
- F4 corrupt / non-envelope lines -> counted and warned to stderr; valid
  events still reported (exit 0).
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

try:
    from src.kaizen_session_runner import DEFAULT_TELEMETRY_PATH
    from src.telemetry import parse_events
except ImportError:
    from kaizen_session_runner import DEFAULT_TELEMETRY_PATH  # type: ignore[no-redef]
    from telemetry import parse_events  # type: ignore[no-redef]


@dataclass
class SessionSummary:
    """One session's telemetry, derived from its canonical events."""

    session_id: str
    started_at: str | None = None
    finished_at: str | None = None
    duration_seconds: float | None = None
    status: str | None = None
    event_count: int = 0
    error_count: int = 0
    vault_writes: int = 0


def _parse_ts(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def summarize_events(
    events: list[dict], session_id: str | None = None
) -> list[SessionSummary]:
    """Summarize canonical events, one :class:`SessionSummary` per session.

    Sessions are grouped by ``session_id`` in first-seen order. Returns an
    empty list when nothing matches (including a non-matching *session_id*).
    """
    if session_id is not None:
        events = [e for e in events if e.get("session_id") == session_id]

    by_session: dict[str, list[dict]] = {}
    for ev in events:
        sid = ev.get("session_id")
        if sid is None:
            continue
        by_session.setdefault(sid, []).append(ev)

    summaries: list[SessionSummary] = []
    for sid, group in by_session.items():
        started = next(
            (e for e in group if e.get("event_type") == "session_started"), None
        )
        finished = next(
            (e for e in group if e.get("event_type") == "session_finished"), None
        )
        summary = SessionSummary(session_id=sid)
        summary.started_at = (started or {}).get("timestamp")
        summary.finished_at = (finished or {}).get("timestamp")
        start_ts = _parse_ts(summary.started_at)
        finish_ts = _parse_ts(summary.finished_at)
        if start_ts is not None and finish_ts is not None:
            summary.duration_seconds = (finish_ts - start_ts).total_seconds()
        if finished is not None:
            summary.status = (finished.get("result") or {}).get("status")
        summary.event_count = len(group)
        summary.error_count = sum(1 for e in group if e.get("event_type") == "error")
        summary.vault_writes = sum(
            1 for e in group if str(e.get("event_type", "")).startswith("vault_write")
        )
        summaries.append(summary)
    return summaries


def format_report(summaries: list[SessionSummary]) -> str:
    """Render the summaries as a plain-text per-session report."""
    lines = ["Session report", "=============="]
    if not summaries:
        lines.append("(no sessions found)")
        return "\n".join(lines) + "\n"
    for s in summaries:
        duration = (
            f"{s.duration_seconds:.3f}" if s.duration_seconds is not None else "n/a"
        )
        lines.append(f"session_id: {s.session_id}")
        lines.append(f"  started:  {s.started_at or 'n/a'}")
        lines.append(f"  finished: {s.finished_at or 'n/a'}")
        lines.append(f"  duration_seconds: {duration}")
        lines.append(f"  status:   {s.status or 'n/a'}")
        lines.append(
            "  events:   "
            f"{s.event_count} (errors: {s.error_count}, "
            f"vault_writes: {s.vault_writes})"
        )
    return "\n".join(lines) + "\n"


def _default_telemetry_path() -> Path:
    return Path(os.environ.get("FB_TELEMETRY_PATH", str(DEFAULT_TELEMETRY_PATH)))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Summarize canonical session telemetry (JSONL) per session, "
            "as emitted by kaizen_session_runner."
        )
    )
    parser.add_argument(
        "--telemetry-path",
        type=Path,
        default=None,
        help="JSONL telemetry file (default: FB_TELEMETRY_PATH or "
        f"{DEFAULT_TELEMETRY_PATH}).",
    )
    parser.add_argument(
        "--session-id",
        default=None,
        help="Only report the session with this session_id.",
    )
    return parser


def run_from_args(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    log_path = args.telemetry_path or _default_telemetry_path()
    if not log_path.is_file():
        print(f"error: telemetry file not found: {log_path}", file=sys.stderr)
        return 1

    parsed = parse_events(log_path)
    summaries = summarize_events(parsed.events, session_id=args.session_id)

    if args.session_id is not None and not summaries:
        print(
            f"error: no events for session_id {args.session_id} in {log_path}",
            file=sys.stderr,
        )
        return 1

    if parsed.invalid_lines or parsed.schema_errors:
        print(
            f"warning: {parsed.invalid_lines} invalid line(s) and "
            f"{parsed.schema_errors} schema error(s) skipped",
            file=sys.stderr,
        )

    sys.stdout.write(format_report(summaries))
    return 0


if __name__ == "__main__":
    sys.exit(run_from_args())
