"""Regression case: hook-denied failures were classified as ``other``.

Real failure episode: session 3ea0a36e (2026-08-30), extracted verbatim in
``tests/test_retry_episodes.py`` -- a PreToolUse hook *ran* and returned a
deny decision (``BLOCKED: --no-verify flag is not allowed``), but
``src/retry_episodes.classify`` had no bucket for it, so the failure fell
into ``other`` and did not count as workflow cost. That is the same
invisibility bug the module warns about for classifier denials: a harness
refusal lumped with unrecognised failures.

Fix: classify ``hook error`` + ``BLOCKED:`` content as ``hook-denied`` and
include it in ``WORKFLOW_KINDS`` (T13, 2026-09-13).

sha_before: 1f8ad7fe7014365f03ec5af71b481085adc9870c
sha_after: 16baa571536a77616d4fcb18a354bad8ba69939e

Per vault skill ``ai-regression-testing`` ("Recurring Failure to Regression
Case"): this test fails on ``sha_before`` and passes on ``sha_after``/HEAD.
It deliberately asserts the literal kind ``"hook-denied"`` instead of
importing the ``HOOK_DENIED`` constant, so on ``sha_before`` it fails by
misclassification (``other``), not merely by a missing import.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.retry_episodes import classify, scan_file

# EXTRACTED from a real errored tool_result, session 3ea0a36e (2026-08-30).
HOOK_DENIED_TEXT = (
    "PreToolUse:Bash hook error: [node -e \"const p=require('path');"
    "const r=(()=>{var e=process.env.CLAUDE_PLUGIN_ROOT;"
    '..."]: BLOCKED: --no-verify flag is not allowed with git commit. '
    "Git hooks must not be bypassed."
)


def test_hook_denial_is_classified_as_hook_denied_not_other() -> None:
    assert classify(HOOK_DENIED_TEXT) == "hook-denied"
    assert classify(HOOK_DENIED_TEXT) != "other"


def test_hook_denial_counts_as_workflow_cost(tmp_path: Path) -> None:
    records = [
        {
            "type": "assistant",
            "timestamp": "2026-08-30T10:00:00Z",
            "message": {
                "content": [
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}
                ]
            },
        },
        {
            "type": "user",
            "timestamp": "2026-08-30T10:00:00Z",
            "message": {
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "is_error": True,
                        "content": HOOK_DENIED_TEXT,
                    }
                ]
            },
        },
    ]
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    episode = scan_file(path)[0]
    assert episode.kinds()["hook-denied"] == 1
    assert episode.workflow_cost() == 1
