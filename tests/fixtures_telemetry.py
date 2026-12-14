"""Real telemetry format samples (M06/TD14: fixtures de formatos reales).

Each fixture is a verbatim shape observed in production data, so readers are
tested against what the files actually contain, not against a shape the author
imagined. Three families:

- ``LEGACY_FLAT_FIRE``: the pre-2026-08-24 flat ``usage.jsonl`` entry (no
  canonical envelope). Copied from the real vault log.
- ``CANONICAL_SKILL_RUN``: the canonical U4 ``skill_run`` envelope written by
  :mod:`src.skill_logger` since 2026-08-24. Copied from the real vault log.
- ``CLAUDE_TRANSCRIPT_RECORD``: a Claude Code transcript record as parsed by
  :mod:`src.usage_report` (``tool_use`` block under ``message.content``).
"""

from __future__ import annotations

LEGACY_FLAT_FIRE = {
    "timestamp": "2026-08-05T16:45:27.774Z",
    "event": "fire",
    "skill": "update-config",
    "session_id": "0b481971-14a9-4f0c-8433-cbc6f9431992",
    "cwd": "/mnt/a/dev/frankenbrain",
}

CANONICAL_SKILL_RUN = {
    "schema_version": "1.0",
    "event_id": "evt_3e47401c86fc4e238a11796d591417b9",
    "timestamp": "2026-08-29T02:39:14.850Z",
    "session_id": "70423524-9f8c-42a9-9bbf-43a498997bb1",
    "run_id": None,
    "actor": {"runtime": "claude-code", "agent": None, "model": None},
    "project": "frankenbrain",
    "event_type": "skill_run",
    "payload": {
        "skill": "using-vault-bridges",
        "input_sha256": "a" * 64,
        "input_bytes": 12,
        "output_sha256": "b" * 64,
        "output_bytes": 34,
        "context": None,
    },
    "result": {"status": "success"},
}

CLAUDE_TRANSCRIPT_RECORD = {
    "type": "assistant",
    "message": {
        "role": "assistant",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_01",
                "name": "Skill",
                "input": {"skill": "council"},
            }
        ],
    },
}
