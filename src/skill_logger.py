"""Append one skill-usage event to a JSONL log file (canonical U4 envelope).

Since 2026-08-24 entries carry the canonical envelope of :mod:`src.telemetry`
(``event_type="skill_run"``) instead of the retired flat shape -- closing the
second half of the usage.jsonl envelope migration. Readers that accept both
shapes (:mod:`src.usage_report`) keep working unchanged.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from src.telemetry import build_event, content_sha256

RESULT_CHOICES = ("success", "partial", "failure")


def log_skill_usage(
    skill: str,
    input: str,
    output: str,
    *,
    context: str | None = None,
    result: str,
    session_id: str | None = None,
    log_path: Path,
    runtime: str | None = None,
    agent: str | None = None,
    model: str | None = None,
) -> dict:
    """Append one canonical ``skill_run`` event to *log_path* and return it.

    Privacy (contract 0.3): *input* and *output* are stored as SHA-256
    digests plus byte lengths -- never verbatim. *context* is the documented
    exception: a short annotation typed by the operator for their own later
    reading, so hashing it would erase its only purpose.

    *session_id* stays ``None`` when unknown: this is manual capture with no
    harness nearby, and an absent id is a fact -- readers treat such entries
    as additive rather than guessing an identity for them.

    M06/TD14: *runtime*, *agent* and *model* default to ``None`` rather than
    a guessed value -- an event without that information is a fact, not a zero.
    The caller (or the workspace descriptor's ``defaults.runtime``) supplies the
    real actor identity.

    Raises:
        ValueError: if *result* is not one of RESULT_CHOICES.
    """
    if result not in RESULT_CHOICES:
        raise ValueError(f"result must be one of {RESULT_CHOICES}, got {result!r}")

    entry = build_event(
        "skill_run",
        payload={
            "skill": skill,
            "input_sha256": content_sha256(input),
            "input_bytes": len(input.encode("utf-8")),
            "output_sha256": content_sha256(output),
            "output_bytes": len(output.encode("utf-8")),
            "context": context,
        },
        result_status=result,
        session_id=session_id,
        runtime=runtime,
        agent=agent,
        model=model,
    )

    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    return entry


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Append one skill-usage event to a JSONL log file."
    )
    parser.add_argument("--skill", required=True, help="Name of the skill used.")
    parser.add_argument("--input", required=True, help="Input provided to the skill.")
    parser.add_argument("--output", required=True, help="Output produced by the skill.")
    parser.add_argument("--context", default=None, help="Optional context note.")
    parser.add_argument("--session-id", default=None, help="Session id, when known.")
    parser.add_argument(
        "--result",
        required=True,
        choices=RESULT_CHOICES,
        help="Outcome of the skill run.",
    )
    parser.add_argument(
        "--runtime",
        default=None,
        help="actor.runtime (default: descriptor defaults.runtime, else None).",
    )
    parser.add_argument("--agent", default=None, help="actor.agent.")
    parser.add_argument("--model", default=None, help="actor.model.")
    parser.add_argument(
        "--log-path",
        default=None,
        help="Path to the JSONL log file. Overrides SKILLS_LOG_PATH env var. "
        "Canonical log: <vault>/30_Skills/usage.jsonl (U4 envelope format).",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)

    raw_path = args.log_path or os.environ.get("SKILLS_LOG_PATH")
    if not raw_path:
        print(
            "Error: provide --log-path or set SKILLS_LOG_PATH in the environment.",
            file=sys.stderr,
        )
        sys.exit(1)

    runtime = args.runtime
    if runtime is None:
        from src.workspace import declared_runtime, _core_root

        descriptor_runtime = declared_runtime(_core_root())
        if descriptor_runtime is not None:
            runtime = descriptor_runtime

    entry = log_skill_usage(
        args.skill,
        args.input,
        args.output,
        context=args.context,
        result=args.result,
        session_id=args.session_id,
        log_path=Path(raw_path),
        runtime=runtime,
        agent=args.agent,
        model=args.model,
    )
    print(json.dumps(entry, ensure_ascii=False))


if __name__ == "__main__":
    main()
