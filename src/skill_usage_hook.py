"""Record skill invocations from a Claude Code ``PostToolUse`` hook.

Closes the half-loop named in repo ``SOUL.md`` open question #4. On 2026-08-04
three skills fired in live sessions and ``usage.jsonl`` recorded none of them:
nothing consumed the file, and nothing wrote to it either. ``skill_logger``
requires ``input``, ``output`` and ``result`` -- things a hook cannot know at
invocation time -- so a fire is recorded as its own event shape rather than by
inventing values for fields the hook has no access to.

Two event kinds share ``usage.jsonl``, both canonical U4 now:

``skill_fire`` (here)
    ``event_type="skill_fire"``, skill name inside ``payload``,
    ``actor.runtime="claude-code"``.
    ``result.status="unknown"`` on purpose: a fire records that the harness
    selected a skill, not how the run went -- inventing "success" here would
    be exactly the null-dressed-as-zero the contract forbids.
``skill_run`` (:mod:`src.skill_logger` / :mod:`src.run_skill`)
    Deliberate capture with an outcome; content hashed per the privacy rule,
    optional ``session_id`` for dedup. Legacy flat entries (fires and runs)
    remain in the file and every reader accepts them.

Fire events carry no ``karpathy_flags``: those were input to the judgment layer
retired on 2026-08-03, and propagating four permanent nulls into every new
record would be spreading residue.

**The tool-input shape is not guaranteed.** Claude Code does not document the
``Skill`` tool's input schema, so the skill name is looked up across several
plausible keys and the raw input is preserved when none match. Guessing a key
and silently logging ``null`` would produce a file that looks like telemetry and
is not -- the failure mode this project retired an evaluator over.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from src.telemetry import build_event

#: Keys that have been observed or are plausible for the Skill tool's input.
#: Ordered by preference. Extend after verifying against a real payload rather
#: than by guessing more names.
_NAME_KEYS = ("skill", "name", "skill_name", "command")

SKILL_TOOL_NAME = "Skill"

#: Outcome labels a fire may carry (B2). ``unknown`` stays the default: a fire
#: records that the harness selected a skill, not how the run went. A human (or
#: a later instrument) may attach ``used``/``discarded``/``misfire``.
RESULT_STATUSES = ("unknown", "used", "discarded", "misfire")


def extract_skill_name(tool_input: object) -> str | None:
    """Return the skill name from a ``Skill`` tool input, or ``None``.

    ``None`` means "the shape was not recognised", which is recorded honestly
    rather than collapsed into a fake name.
    """
    if isinstance(tool_input, str):
        return tool_input.strip() or None
    if not isinstance(tool_input, dict):
        return None
    for key in _NAME_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def build_fire_event(
    payload: dict, *, now: str | None = None, result_status: str = "unknown"
) -> dict | None:
    """Return the JSONL entry for a skill fire, or ``None`` if not one.

    ``None`` for any tool that is not ``Skill`` -- a ``PostToolUse`` hook with a
    matcher may still be invoked broadly, so the filter lives here too.

    The entry is a canonical U4 envelope (see :mod:`src.telemetry`): the skill
    name and any unrecognised-input evidence travel in ``payload``,
    ``session_id`` stays a top-level envelope key (the transcript dedup in
    :mod:`src.usage_report` keys on it), and ``result.status`` stays
    ``"unknown"`` because outcome is not knowable at fire time.

    *result_status* (B2) lets a caller attach a human outcome label --
    ``used``/``discarded``/``misfire`` -- to a fire. ``unknown`` is the default
    and the only value a hook can honestly write on its own.
    """
    if result_status not in RESULT_STATUSES:
        raise ValueError(
            f"result_status must be one of {RESULT_STATUSES}, got {result_status!r}"
        )
    if payload.get("tool_name") != SKILL_TOOL_NAME:
        return None

    tool_input = payload.get("tool_input")
    name = extract_skill_name(tool_input)

    event_payload: dict = {"skill": name, "cwd": payload.get("cwd")}
    if name is None:
        # Preserve the evidence so the key list can be corrected from a real
        # payload instead of another guess.
        event_payload["unrecognised_input"] = tool_input
    return build_event(
        "skill_fire",
        payload=event_payload,
        result_status=result_status,
        session_id=payload.get("session_id"),
        runtime="claude-code",
        timestamp=now,
    )


def append_event(entry: dict, log_path: Path) -> None:
    """Append one JSON line. Creates parent directories."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def handle(raw: str, log_path: Path) -> dict | None:
    """Parse hook stdin, append a fire event if applicable, return it."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    entry = build_fire_event(payload)
    if entry is not None:
        append_event(entry, log_path)
    return entry


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="PostToolUse hook: record Skill invocations to usage.jsonl."
    )
    p.add_argument(
        "--log-path",
        default=None,
        help="JSONL log file. Overrides SKILLS_LOG_PATH.",
    )
    return p


def main(argv: list[str] | None = None) -> None:
    """Read the hook payload from stdin. Never fails the tool call.

    A telemetry hook that can break the operator's session is worse than no
    telemetry, so every path exits 0 and diagnostics go to stderr.
    """
    args = _build_parser().parse_args(argv)
    raw_path = args.log_path or os.environ.get("SKILLS_LOG_PATH")
    if not raw_path:
        print("skill_usage_hook: no --log-path or SKILLS_LOG_PATH", file=sys.stderr)
        return

    try:
        handle(sys.stdin.read(), Path(raw_path))
    except OSError as exc:  # pragma: no cover - defensive
        print(f"skill_usage_hook: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
