"""``PreToolUse`` guard: checkpoints may be superseded, never rewritten.

Replaces the deny rule ``Edit(/mnt/a/Obsidian/LLM_Workspace/20_Checkpoints/**)``,
which had two defects (``backlog.md`` B8).

**It bound one mount.** The path is the WSL one. The same vault mounts elsewhere
under Cowork, where the rule simply did not apply -- so the protection existed in
one harness and not the other, which is harder to notice than absent. This guard
matches on a *path segment* instead, so it holds wherever the vault is mounted.

**A glob cannot express the actual rule.** The rule is "supersede, never rewrite":
creating a new checkpoint is the intended workflow, overwriting an existing one
destroys the record. A deny pattern can only say "no Edit here", so it had to leave
``Write`` open to permit authorship -- and ``Write`` overwrites.

**The boundary is git, not existence.** The first version of this guard keyed off
"does the file already exist", which was a proxy and a bad one: it would have denied
a session editing the checkpoint it had just written, mid-session, which is normal
authorship. A guardrail that blocks the correct workflow gets switched off, and a
disabled checker protects nothing. What the rule actually means by "history" is
*committed* -- so ``git ls-files --error-unmatch`` is the test. Tracked means the
record is in the audit trail and must not be rewritten; untracked means it is still
being drafted.

Why the rule matters, in one example: the 2026-08-04 agent measurement was wrong,
and the value came from keeping the wrong version beside the correction. A harness
that can silently rewrite a checkpoint can erase the evidence of its own errors.

Protocol is documented, not guessed (repo ``SOUL.md`` open question #10):
``PreToolUse`` receives ``{"tool_name": ..., "tool_input": {...}}`` on stdin, and
blocks by printing ``hookSpecificOutput.permissionDecision = "deny"``.

**2026-08-13 -- the hook was not enough.** ``check_file`` was built
"bridge-callable" so a non-Claude-Code runtime (Cowork, a future write-capable
agent) could call the rule directly, but nothing ever did: the single vault
writer (``src._vault.write_note_file``, U-WRITE-01/02) had no idea this guard
existed. ``is_guarded_path``/``is_committed_history`` now live in ``_vault.py``
and are imported here rather than duplicated, so the writer enforces the rule
for every caller and this module is one of two, not the only, place it runs.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from typing import Callable

try:
    from src._vault import GUARDED_SEGMENT, is_committed_history, is_guarded_path
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import (  # type: ignore[no-redef]
        GUARDED_SEGMENT,
        is_committed_history,
        is_guarded_path,
    )

#: Tools that modify an existing file in place. Always denied inside the guarded
#: directory -- there is no benign in-place edit of a historical record.
EDIT_TOOLS = ("Edit", "MultiEdit", "NotebookEdit")

#: Tools that write a whole file. Denied only when the target already exists:
#: this is how new checkpoints are authored.
WRITE_TOOLS = ("Write",)

_REASON_EDIT = (
    "Checkpoints are an append-only record: they say what was believed at the "
    "time, and correcting one destroys the evidence of what went wrong. "
    "Supersede it with a new checkpoint instead, or add a banner to the top via "
    "a new file. (frankenbrain PreToolUse guard; see backlog.md B8)"
)
_REASON_OVERWRITE = (
    "This checkpoint is committed to git, so writing it would overwrite history. "
    "Create a new checkpoint instead -- new and uncommitted ones are editable. "
    "(frankenbrain PreToolUse guard; see backlog.md B8)"
)


def decide(
    payload: dict, *, tracked: Callable[[str], bool] | None = None
) -> str | None:
    """Return a denial reason, or ``None`` to allow.

    *tracked* is injected so the decision is testable without a git repository,
    and so both branches are exercised deterministically.
    """
    is_tracked = is_committed_history if tracked is None else tracked

    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None

    file_path = tool_input.get("file_path")
    if not is_guarded_path(file_path):
        return None
    assert isinstance(file_path, str)  # narrowed by is_guarded_path

    if tool not in EDIT_TOOLS and tool not in WRITE_TOOLS:
        return None

    # Not yet committed: this is a checkpoint being drafted, and editing your own
    # in-progress work is the intended workflow, not a rewrite of the record.
    if not is_tracked(file_path):
        return None

    return _REASON_EDIT if tool in EDIT_TOOLS else _REASON_OVERWRITE


@dataclass(frozen=True)
class GuardVerdict:
    """Runtime-agnostic result of the checkpoint guard for one file operation."""

    allowed: bool
    reason: str | None = None


def check_file(
    file_path: str,
    *,
    tool_name: str = "Edit",
    tracked: Callable[[str], bool] | None = None,
) -> GuardVerdict:
    """Bridge-callable checkpoint guard: allow/deny for a direct tool operation.

    The hook path (:func:`main`) only fires inside a harness that speaks the
    ``PreToolUse`` stdin protocol, so an Ollama/Hermes runtime never inherits the
    protection. This is the same rule (:func:`decide`) exposed as a plain
    function any bridge or runtime can call -- contract 0.2, "the hook is
    additional defence, the bridge is the boundary."
    """
    payload = {"tool_name": tool_name, "tool_input": {"file_path": file_path}}
    reason = decide(payload, tracked=tracked)
    return GuardVerdict(allowed=reason is None, reason=reason)


def render_decision(reason: str | None) -> str | None:
    """The documented ``PreToolUse`` deny payload, or ``None`` when allowing.

    Staying silent on allow matters: a hook that prints on every call would put
    noise into every tool use, and a noisy checker is a disabled checker.
    """
    if reason is None:
        return None
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason,
            }
        }
    )


def handle(raw: str, *, tracked: Callable[[str], bool] | None = None) -> str | None:
    """Parse hook stdin and return the deny payload, or ``None``.

    Unparseable input allows the call. This guard only ever denies one narrow
    case; if it cannot read the payload it cannot know it is that case, and a
    guard that blocks everything it does not understand would break the session
    it is meant to protect. The uncertainty goes to stderr rather than being
    swallowed.
    """
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        print("checkpoint_guard: unparseable payload, allowing", file=sys.stderr)
        return None
    if not isinstance(payload, dict):
        print("checkpoint_guard: payload is not an object, allowing", file=sys.stderr)
        return None
    return render_decision(decide(payload, tracked=tracked))


def main(argv: list[str] | None = None) -> None:
    """Two entry points for the same rule.

    Hook mode (no ``--check-file``): read the ``PreToolUse`` payload from stdin
    and print the deny JSON. Bridge mode (``--check-file <path>``): evaluate one
    file operation directly and exit 0 on allow, 1 on deny -- usable by any
    runtime without a harness hook protocol.
    """
    parser = argparse.ArgumentParser(
        description="Checkpoint guard: checkpoints may be superseded, never rewritten."
    )
    parser.add_argument(
        "--check-file",
        default=None,
        help="Bridge mode: file to check (instead of reading hook stdin).",
    )
    parser.add_argument(
        "--tool",
        default="Edit",
        help="Bridge mode: tool name to evaluate against (default: Edit).",
    )
    args = parser.parse_args(argv)

    if args.check_file is not None:
        verdict = check_file(args.check_file, tool_name=args.tool)
        if verdict.allowed:
            print("allow")
            return
        print(f"deny: {verdict.reason}")
        sys.exit(1)

    out = handle(sys.stdin.read())
    if out:
        print(out)


if __name__ == "__main__":
    main()
