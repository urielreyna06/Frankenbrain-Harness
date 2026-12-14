"""Neutral runtime contracts for the read-only bridge loop (T20, M04/TD12).

These are the types and policies that describe *what* the loop may do, with no
transport, no subprocess, no model calls, and no telemetry I/O.  The runtime
(``src.ollama_bridge``) imports them; ``src.terminal_contracts`` and the
scheduler consume them without dragging in the runtime.

Invariants:
- No I/O, no subprocess, no ``ollama`` calls.  Pure data + pure validation.
- ``ALLOWED_TOOLS`` is the single deny-by-default tool policy.  The runtime
  and the scheduler must not redefine it.
- ``_rule_id_canonical`` is content-addressed and versioned; changing the
  canonical form changes the rule id, so it is stable by construction.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from src.telemetry import content_sha256


class BridgeError(Exception):
    """Base for every bridge-loop failure. Carries a machine code + exit code."""

    code = "bridge_error"
    exit_code = 8

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class ModelUnavailableError(BridgeError):
    code = "model_unavailable"
    exit_code = 2


class InvalidModelOutputError(BridgeError):
    code = "invalid_model_output"
    exit_code = 3


class ToolDeniedError(BridgeError):
    code = "tool_denied"
    exit_code = 4


class InvalidArgsError(BridgeError):
    code = "invalid_args"
    exit_code = 5


class ModelTimeoutError(BridgeError):
    code = "per_step_timeout"
    exit_code = 6


class TelemetryError(BridgeError):
    code = "telemetry_error"
    exit_code = 7


#: Arg keys that may never arrive from the model, even under an allowed tool.
_FORBIDDEN_ARG_KEYS = frozenset(
    {
        "out",
        "output",
        "graph",
        "vault",
        "telemetry",
        "no_telemetry",
        "force",
        "snapshot",
        "expect_head",
        "checkpoint",
        "shell",
        "exec",
    }
)


def _strip_wikilink_brackets(value: str) -> str:
    """Unwrap a ``[[node]]`` value to the bare id/stem navi_query expects.

    Models echo node references in the vault's native ``[[wikilink]]``
    syntax; navi_query resolves ids and stems only, never the brackets.
    """
    text = str(value).strip()
    if text.startswith("[[") and text.endswith("]]"):
        return text[2:-2].strip()
    return text


@dataclass(frozen=True)
class ToolSpec:
    """One allowed read-only bridge plus how to build its argv."""

    name: str
    module: str
    subcommands: dict[str, tuple[str, ...]] | None = None
    required_args: tuple[str, ...] = ()
    optional_flags: tuple[str, ...] = ()
    fixed_flags: tuple[str, ...] = ()
    forbidden_args: frozenset[str] = _FORBIDDEN_ARG_KEYS

    def build_argv(
        self,
        args: dict,
        *,
        vault: Path,
        graph: Path,
        python: str,
    ) -> list[str]:
        """Validate *args* against the spec and return the CLI argv.

        The bridge injects *fixed_flags* (``--vault``, ``--graph``,
        ``--no-telemetry``) itself; the model only supplies query arguments.
        Raises ``InvalidArgsError`` on any forbidden/unknown key, a missing
        required key, or an unknown subcommand.
        """
        if self.subcommands is not None:
            command = args.get("command")
            if command not in self.subcommands:
                raise InvalidArgsError(
                    f"{self.name}: unknown subcommand {command!r} "
                    f"(expected {sorted(self.subcommands)})"
                )
            required = self.subcommands[command]
        else:
            command = None
            required = self.required_args

        for key in args:
            if key in self.forbidden_args or key.startswith("-"):
                raise InvalidArgsError(f"{self.name}: forbidden argument {key!r}")
        known = set(required) | set(self.optional_flags)
        if self.subcommands is not None:
            known.add("command")
        for key in args:
            if key not in known:
                raise InvalidArgsError(f"{self.name}: unknown argument {key!r}")
        missing = [key for key in required if key not in args]
        if missing:
            raise InvalidArgsError(
                f"{self.name}: missing required argument(s): {', '.join(missing)}"
            )
        for key in required:
            if not isinstance(args[key], str) or not args[key].strip():
                raise InvalidArgsError(
                    f"{self.name}: argument {key!r} must be a string"
                )
        for key in self.optional_flags:
            if key in args and not isinstance(args[key], bool):
                raise InvalidArgsError(
                    f"{self.name}: argument {key!r} must be a boolean"
                )

        argv = [python, "-m", self.module]
        for flag in self.fixed_flags:
            argv.append(flag.format(vault=vault, graph=graph))
        if command is not None:
            argv.append(command)
        for key in required:
            argv.append(_strip_wikilink_brackets(args[key]))
        for flag in self.optional_flags:
            if args.get(flag):
                argv.append("--" + flag.replace("_", "-"))
        return argv


#: Mechanical whitelist: the only bridges this loop may ever run (deny-by-default).
ALLOWED_TOOLS: dict[str, ToolSpec] = {
    "navi_query": ToolSpec(
        name="navi_query",
        module="src.navi_query",
        subcommands={
            "neighbors": ("node",),
            "path": ("source", "target"),
            "explain": ("node",),
        },
        fixed_flags=("--graph", "{graph}", "--no-telemetry"),
    ),
    "read_note": ToolSpec(
        name="read_note",
        module="src.read_note",
        required_args=("path",),
        optional_flags=("summary",),
        fixed_flags=("--vault", "{vault}"),
    ),
    "navi_drift": ToolSpec(
        name="navi_drift",
        module="src.navi_drift",
        fixed_flags=("--vault", "{vault}", "--graph", "{graph}"),
    ),
}


_VAULT_TAXONOMY = frozenset({"00_System", "10_Specs", "20_Checkpoints", "30_Skills"})


@dataclass(frozen=True)
class BoundedWritePolicy:
    """Opt-in limits for draft notes written by a local model."""

    write_prefix: str = "00_System/drafts"
    max_writes: int = 1
    max_write_bytes: int = 16384


def _relative_parts(value: str, name: str) -> tuple[str, ...]:
    if (
        not isinstance(value, str)
        or not value
        or value.startswith("/")
        or "\\" in value
        or ":" in value
        or "\x00" in value
    ):
        raise ValueError(f"{name} must be a relative vault path")
    parts = tuple(value.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"{name} contains an invalid segment")
    return parts


def validate_bounded_write_policy(policy: BoundedWritePolicy, vault: Path) -> None:
    """Reject unsafe write scope and nonpositive budgets before model calls."""
    parts = _relative_parts(policy.write_prefix, "write_prefix")
    if len(parts) < 2 or parts[0] not in _VAULT_TAXONOMY:
        raise ValueError("write_prefix must be inside a vault taxonomy folder")
    if policy.write_prefix == "00_System/decision-log.md":
        raise ValueError("decision-log.md cannot be a write prefix")
    root = Path(vault).resolve()
    if not (root / policy.write_prefix).resolve().is_relative_to(root):
        raise ValueError("write_prefix escapes vault")
    if (
        type(policy.max_writes) is not int
        or type(policy.max_write_bytes) is not int
        or policy.max_writes < 1
        or policy.max_write_bytes < 1
    ):
        raise ValueError("write budgets must be >= 1")


def validate_draft_note_args(
    args: dict, policy: BoundedWritePolicy, vault: Path
) -> str:
    """Validate a draft call and return its vault-relative path."""
    if not isinstance(args, dict) or set(args) != {"path", "content"}:
        raise InvalidArgsError("write_draft_note requires only path and content")
    try:
        _relative_parts(args["path"], "path")
    except ValueError as exc:
        raise InvalidArgsError(str(exc)) from exc
    rel_path = args["path"]
    if not rel_path.endswith(".md"):
        raise InvalidArgsError("path must end in .md")
    prefix = (Path(vault) / policy.write_prefix).resolve()
    target = (Path(vault) / rel_path).resolve()
    if not target.is_relative_to(prefix) or target == prefix:
        raise InvalidArgsError("path escapes write_prefix")
    if target.exists() or target.is_symlink():
        raise InvalidArgsError("draft note already exists")
    content = args["content"]
    if not isinstance(content, str) or not content.strip():
        raise InvalidArgsError("content must be a nonempty string")
    try:
        content_bytes = content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InvalidArgsError("content must be valid UTF-8") from exc
    if len(content_bytes) > policy.max_write_bytes:
        raise InvalidArgsError("content exceeds max_write_bytes")
    return rel_path


#: JSON value types that can appear in tool args.
TerminalArgValue = str | bool | int | float | None


@dataclass(frozen=True)
class TerminalCompletionPolicy:
    """Opt-in, deny-by-default policy for bridge-level loop termination.

    When set on ``run_loop``, the bridge closes the loop after a specific
    tool succeeds with specific args and output, without asking the model
    to stop.  All fields must match exactly -- any mismatch means the
    policy does not trigger and the loop continues normally.

    This policy proves only that the declared terminal tool contract
    completed successfully; it does not prove semantic satisfaction of the
    user's natural-language objective.
    """

    tool: str
    required_args: tuple[tuple[str, TerminalArgValue], ...]
    min_output_bytes: int = 1
    require_item_count: bool = False


def _validate_terminal_completion_policy(policy: TerminalCompletionPolicy) -> None:
    """Validate a policy at run_loop entry, before any model call.

    Raises ``ValueError`` on any invalid configuration.
    """
    if policy.tool not in ALLOWED_TOOLS:
        raise ValueError(
            f"unknown tool {policy.tool!r}; " f"valid: {sorted(ALLOWED_TOOLS)}"
        )
    if policy.min_output_bytes < 1:
        raise ValueError(
            f"min_output_bytes must be >= 1, got {policy.min_output_bytes}"
        )
    keys = [k for k, _v in policy.required_args]
    if len(keys) != len(set(keys)):
        seen: set[str] = set()
        dupes: list[str] = []
        for k in keys:
            if k in seen:
                dupes.append(k)
            seen.add(k)
        raise ValueError(f"duplicate arg keys: {dupes}")

    spec = ALLOWED_TOOLS[policy.tool]
    # Determine which subcommand (if any) and its required args
    if spec.subcommands is not None:
        cmd = dict(policy.required_args).get("command")
        if cmd is None:
            raise ValueError(
                f"{policy.tool}: subcommand tool requires 'command' in required_args"
            )
        if cmd not in spec.subcommands:
            raise ValueError(
                f"{policy.tool}: invalid command {cmd!r} "
                f"(expected {sorted(spec.subcommands)})"
            )
        known = {"command"} | set(spec.subcommands[cmd])
    else:
        known = set(spec.required_args) | set(spec.optional_flags)

    for k, _v in policy.required_args:
        if k not in known:
            raise ValueError(
                f"{policy.tool}: arg {k!r} not allowed " f"(known: {sorted(known)})"
            )

    # Check required args for the subcommand are present
    if spec.subcommands is not None:
        cmd = dict(policy.required_args).get("command")
        required = set(spec.subcommands[cmd]) - {"command"}
        present = {k for k, _v in policy.required_args} - {"command"}
        missing = required - present
        if missing:
            raise ValueError(
                f"{policy.tool}: missing required arg(s) for "
                f"command {cmd!r}: {sorted(missing)}"
            )
    else:
        present = {k for k, _v in policy.required_args}
        missing = set(spec.required_args) - present
        if missing:
            raise ValueError(
                f"{policy.tool}: missing required arg(s): {sorted(missing)}"
            )


def _check_terminal_completion(
    policy: TerminalCompletionPolicy | None,
    step: Step,
    raw_args: dict,
) -> bool:
    """Check if terminal completion policy is satisfied.

    Returns True if the policy matches, False otherwise.
    Pure function: no I/O, no side effects.
    """
    if policy is None:
        return False
    if step.tool != policy.tool:
        return False
    if step.status != "completed":
        return False
    if step.exit_code != 0:
        return False
    if step.output_bytes < policy.min_output_bytes:
        return False
    if policy.require_item_count and step.item_count is None:
        return False
    return dict(policy.required_args) == raw_args


def _rule_id_canonical(policy: TerminalCompletionPolicy) -> str:
    """Return a content-addressed SHA-256 of the policy's canonical
    representation (versioned, all fields in deterministic order)."""
    return content_sha256(
        json.dumps(
            {
                "version": 1,
                "tool": policy.tool,
                "required_args": policy.required_args,
                "min_output_bytes": policy.min_output_bytes,
                "require_item_count": policy.require_item_count,
            },
            sort_keys=True,
        )
    )


@dataclass
class Step:
    """One executed/rejected step of the loop."""

    index: int
    tool: str
    status: str  # completed | rejected | error | timeout
    exit_code: int | None = None
    output_bytes: int = 0
    duration_ms: int = 0
    error: str | None = None
    item_count: int | None = None
    invalid_json_retries: int = 0

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "tool": self.tool,
            "status": self.status,
            "exit_code": self.exit_code,
            "output_bytes": self.output_bytes,
            "duration_ms": self.duration_ms,
            "error": self.error,
            "item_count": self.item_count,
            "invalid_json_retries": self.invalid_json_retries,
        }


@dataclass
class LoopResult:
    """The outcome of one loop run, plus the read-only verification."""

    ok: bool
    reason: str
    exit_code: int
    steps: list[Step] = field(default_factory=list)
    writes: list[dict] = field(default_factory=list)
    duration_ms: int = 0
    tokens: dict | None = None
    graph_sha256_before: str | None = None
    graph_sha256_after: str | None = None
    vault_head_before: str | None = None
    vault_head_after: str | None = None
    read_only_ok: bool = False
    final_message: str | None = None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "exit_code": self.exit_code,
            "steps": [step.to_dict() for step in self.steps],
            "writes": self.writes,
            "duration_ms": self.duration_ms,
            "tokens": self.tokens,
            "graph_sha256_before": self.graph_sha256_before,
            "graph_sha256_after": self.graph_sha256_after,
            "vault_head_before": self.vault_head_before,
            "vault_head_after": self.vault_head_after,
            "read_only_ok": self.read_only_ok,
            "final_message": self.final_message,
        }
