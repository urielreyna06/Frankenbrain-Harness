"""Canonical multi-runtime telemetry events (U4, contract 0.3).

Every event is one JSONL line carrying the canonical envelope:

    schema_version, event_id, timestamp, session_id, run_id,
    actor{runtime, agent, model}, project, event_type, payload, result{status}

so a Claude Code session and an Ollama agent can emit the same shape without
depending on any harness's proprietary transcript.

Privacy rules from ``03_phase_0_telemetry_contract.txt``:
- No full prompt/content by default; store ``content_sha256`` instead.
- No ``null`` passed off as zero. A missing value stays ``None`` and the reader
  must not read it as a measured zero.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path

SCHEMA_VERSION = "1.0"
PROJECT = "frankenbrain"

#: Keys every canonical event must carry (contract 0.3 envelope).
REQUIRED_ENVELOPE_KEYS = (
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
)

ACTOR_KEYS = ("runtime", "agent", "model")


def _now_iso() -> str:
    """Current UTC time as ``YYYY-MM-DDTHH:MM:SS.mmmZ``."""
    return (
        datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[
            :-3
        ]
        + "Z"
    )


def _new_event_id() -> str:
    """Return a unique ``evt_`` prefixed id."""
    return "evt_" + uuid.uuid4().hex


def content_sha256(text: str) -> str:
    """SHA-256 hexdigest of *text*. Used in place of storing content verbatim."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_event(
    event_type: str,
    *,
    payload: dict | None = None,
    result_status: str = "success",
    session_id: str | None = None,
    run_id: str | None = None,
    runtime: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    project: str = PROJECT,
    timestamp: str | None = None,
    event_id: str | None = None,
) -> dict:
    """Return one canonical-envelope event dict, without writing anything.

    *runtime*, *agent* and *model* default to ``None`` rather than a guessed
    value -- an event without that information is a fact, not a zero.
    """
    actor: dict = {"runtime": runtime, "agent": agent, "model": model}
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": event_id or _new_event_id(),
        "timestamp": timestamp or _now_iso(),
        "session_id": session_id,
        "run_id": run_id,
        "actor": actor,
        "project": project,
        "event_type": event_type,
        "payload": payload or {},
        "result": {"status": result_status},
    }


def emit_event(
    log_path: Path,
    event_type: str,
    *,
    payload: dict | None = None,
    result_status: str = "success",
    **envelope: object,
) -> dict:
    """Build an event with the canonical envelope and append it to *log_path*."""
    event = build_event(
        event_type,
        payload=payload,
        result_status=result_status,
        **{k: v for k, v in envelope.items() if k in _ENVELOPE_ARGS},
    )
    append_event(event, log_path)
    return event


#: Positional/keyword args :func:`emit_event` forwards into the envelope.
_ENVELOPE_ARGS = {
    "session_id",
    "run_id",
    "runtime",
    "agent",
    "model",
    "project",
    "timestamp",
    "event_id",
}


def append_event(entry: dict, log_path: Path) -> None:
    """Append one JSON line. Creates parent directories."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def emit_session_started(log_path: Path, session_id: str, **envelope: object) -> dict:
    return emit_event(log_path, "session_started", session_id=session_id, **envelope)


def emit_session_finished(log_path: Path, session_id: str, **envelope: object) -> dict:
    return emit_event(log_path, "session_finished", session_id=session_id, **envelope)


def emit_error(
    log_path: Path,
    *,
    error: str,
    context: dict | None = None,
    **envelope: object,
) -> dict:
    """Record an error event (contract's minimal event set).

    The *error* text is a short code/kind, not a full stack trace or prompt --
    content goes in hashed form or in *context* only under an explicit
    debugging mode.
    """
    payload: dict = {"error": error}
    if context:
        payload["context"] = context
    return emit_event(
        log_path, "error", payload=payload, result_status="failed", **envelope
    )


def emit_vault_write_applied(
    log_path: Path,
    *,
    path: str,
    expected_head: str | None,
    actual_head: str | None,
    content: str,
    **envelope: object,
) -> dict:
    """Record a vault write that was applied. Content is hashed, not stored."""
    payload = {
        "operation": "vault_write",
        "path": path,
        "expected_head": expected_head,
        "actual_head": actual_head,
        "content_sha256": content_sha256(content),
        "bytes_written": len(content),
    }
    return emit_event(
        log_path,
        "vault_write_applied",
        payload=payload,
        result_status="success",
        **envelope,
    )


def emit_vault_write_rejected(
    log_path: Path,
    *,
    path: str,
    reason: str,
    expected_head: str | None,
    actual_head: str | None,
    retryable: bool | None,
    requires_human_review: bool | None,
    **envelope: object,
) -> dict:
    """Record a vault write that was rejected, with the structured reason."""
    payload = {
        "operation": "vault_write",
        "path": path,
        "reason": reason,
        "expected_head": expected_head,
        "actual_head": actual_head,
        "retryable": retryable,
        "requires_human_review": requires_human_review,
    }
    return emit_event(
        log_path,
        "vault_write_rejected",
        payload=payload,
        result_status="rejected",
        **envelope,
    )


@dataclass
class ParseResult:
    """What a telemetry file contains, plus what could not be read as truth."""

    events: list[dict] = field(default_factory=list)
    invalid_lines: int = 0
    schema_errors: int = 0
    #: Distinct ``schema_version`` values seen among the valid events. Lets a
    #: reader say which schema a file actually carries (M06/TD14) instead of
    #: assuming the current one -- a file full of legacy events is a fact, not
    #: a silent downgrade.
    schema_versions: set[str] = field(default_factory=set)


def is_canonical_event(obj: object) -> bool:
    """True when *obj* carries every required envelope key and the actor shape.

    Public so readers that must accept mixed files (canonical U4 lines next to
    legacy flat entries) detect the shape from one definition instead of
    re-implementing the contract and drifting away from it.
    """
    if not isinstance(obj, dict):
        return False
    if not all(k in obj for k in REQUIRED_ENVELOPE_KEYS):
        return False
    actor = obj.get("actor")
    return isinstance(actor, dict) and all(k in actor for k in ACTOR_KEYS)


def _is_valid_envelope(obj: dict) -> bool:
    """True when *obj* carries every required envelope key and the actor shape."""
    return is_canonical_event(obj)


def parse_events(log_path: Path) -> ParseResult:
    """Read a telemetry JSONL file into a :class:`ParseResult`.

    Three classes are kept apart, deliberately: valid events, lines that are
    not JSON, and JSON that is not canonical-envelope telemetry. A parser that
    folded the last two together would understate schema violations and look
    authoritative doing it.
    """
    result = ParseResult()
    if not log_path.is_file():
        return result
    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            result.invalid_lines += 1
            continue
        if isinstance(obj, dict) and _is_valid_envelope(obj):
            result.events.append(obj)
            version = obj.get("schema_version")
            if isinstance(version, str):
                result.schema_versions.add(version)
        else:
            result.schema_errors += 1
    return result


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Append a canonical-envelope telemetry event to a JSONL file."
    )
    parser.add_argument(
        "--event-type", required=True, help="One of the contract's event types."
    )
    parser.add_argument("--path", default=None, help="Output JSONL path.")
    parser.add_argument(
        "--session-id", default=None, help="session_id for the envelope."
    )
    parser.add_argument("--run-id", default=None, help="run_id for the envelope.")
    parser.add_argument("--runtime", default=None, help="actor.runtime.")
    parser.add_argument("--agent", default=None, help="actor.agent.")
    parser.add_argument("--model", default=None, help="actor.model.")
    parser.add_argument(
        "--result-status", default="success", help="result.status (default: success)."
    )
    parser.add_argument(
        "--payload-json",
        default=None,
        help="Payload as a JSON object string (content is not hashed here; "
        "use the dedicated vault_write helpers for that).",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)

    raw_path = args.path or _default_telemetry_path()
    if not raw_path:
        print("Error: provide --path or set FB_TELEMETRY_PATH.", file=sys.stderr)
        sys.exit(1)

    payload: dict | None = None
    if args.payload_json is not None:
        try:
            parsed = json.loads(args.payload_json)
        except json.JSONDecodeError:
            print("Error: --payload-json must be a JSON object.", file=sys.stderr)
            sys.exit(1)
        if not isinstance(parsed, dict):
            print("Error: --payload-json must be a JSON object.", file=sys.stderr)
            sys.exit(1)
        payload = parsed

    event = emit_event(
        Path(raw_path),
        args.event_type,
        payload=payload,
        result_status=args.result_status,
        session_id=args.session_id,
        run_id=args.run_id,
        runtime=args.runtime,
        agent=args.agent,
        model=args.model,
    )
    print(json.dumps(event, ensure_ascii=False))


def _default_telemetry_path() -> str | None:
    """Return the configured telemetry path, if any (env var only)."""
    import os

    return os.environ.get("FB_TELEMETRY_PATH")


if __name__ == "__main__":
    main()
