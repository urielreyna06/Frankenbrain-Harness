"""Ollama -> read-only bridge loop (Fase 1, design 2026-08-11).

Status (2026-08-30): **the local transport, not a deprecated one.** The
migration plan originally called for marking this legacy, but the move to
free-tier-only remote models reversed that: every call this loop makes is a
request *not* deducted from the OpenRouter daily allowance, which makes it the
escape valve for quota and the right home for prompt prototyping.
``src/mi_orquestador/`` is the complementary remote path -- stronger reasoning,
metered. Neither supersedes the other; the vault's
``10_Specs/spec-mi-orquestador.md`` records how the two divide the work.

Runs a minimal deterministic loop: an Ollama model proposes one JSON tool call
per step, the bridge validates it against a mechanical whitelist, executes the
read-only bridge via subprocess (no shell), feeds the JSON result back, and
stops on ``{"stop": true, "reason": ...}`` or when the step budget is spent.

Invariants:
- The whitelist is deny-by-default. Only ``navi_query`` / ``read_note`` /
  ``navi_drift`` may run; every other tool name is ``tool_denied`` before any
  subprocess is spawned.
- The bridge never passes a flag it did not inject itself. Args are validated
  against the tool schema; a missing required key, an unknown key, or a
  forbidden key (``out``, ``graph``, ``vault``, ``telemetry``, ... or anything
  starting with ``-``) is ``invalid_args`` and nothing executes.
- Subprocesses run without a shell, with ``capture_output`` and a per-step
  timeout; a hung or failing bridge is surfaced as ``bridge_error`` /
  ``per_step_timeout`` with a bounded exit code, never a hang.
- Read-only is verified, not assumed: graph.json bytes and the vault HEAD are
  snapshotted before the loop and compared after (``read_only_ok``).
- Telemetry is opt-in via ``--telemetry-path`` / ``FB_TELEMETRY_PATH``. The
  vault telemetry file is never written by default. Events use the canonical
  U4 envelope; content travels only as ``content_sha256`` (privacy rule).

Exit codes:
  0 model_stopped, 1 max_steps, 2 model_unavailable, 3 invalid_json,
  4 tool_denied, 5 invalid_args, 6 per_step_timeout, 7 telemetry_error,
  8 bridge_error.
"""

from __future__ import annotations
import re

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

try:
    from src._vault import DEFAULT_VAULT, current_head
    from src.contracts import (
        ALLOWED_TOOLS,
        BoundedWritePolicy,
        BridgeError,
        InvalidArgsError,
        InvalidModelOutputError,
        LoopResult,
        ModelTimeoutError,
        ModelUnavailableError,
        Step,
        TelemetryError,
        TerminalArgValue,
        TerminalCompletionPolicy,
        ToolDeniedError,
        ToolSpec,
        _check_terminal_completion,
        _rule_id_canonical,
        _validate_terminal_completion_policy,
        validate_bounded_write_policy,
        validate_draft_note_args,
    )
    from src.secrets_gate import ALLOW_MARKER, scan_text
    from src.telemetry import content_sha256, emit_event
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import DEFAULT_VAULT, current_head  # type: ignore[no-redef]
    from contracts import (  # type: ignore[no-redef]
        ALLOWED_TOOLS,
        BoundedWritePolicy,
        BridgeError,
        InvalidArgsError,
        InvalidModelOutputError,
        LoopResult,
        ModelTimeoutError,
        ModelUnavailableError,
        Step,
        TelemetryError,
        TerminalArgValue,
        TerminalCompletionPolicy,
        ToolDeniedError,
        ToolSpec,
        _check_terminal_completion,
        _rule_id_canonical,
        _validate_terminal_completion_policy,
        validate_bounded_write_policy,
        validate_draft_note_args,
    )
    from secrets_gate import ALLOW_MARKER, scan_text  # type: ignore[no-redef]
    from telemetry import content_sha256, emit_event  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

RUNTIME = "ollama-bridge"
AGENT = "local-loop"

#: Default graph mirrors N1's derived-artifact location.
DEFAULT_GRAPH = DEFAULT_VAULT / ".frankenbrain" / "graph.json"

#: Seconds for the ``ollama`` CLI subprocesses (availability probe + run).
_OLLAMA_TIMEOUT_S = 10.0


def _ollama_binary() -> str | None:
    """Locate the ``ollama`` executable (WSL also exposes ``ollama.exe``)."""
    for name in ("ollama", "ollama.exe"):
        resolved = shutil.which(name)
        if resolved:
            return resolved
    return None


_SYSTEM_PROMPT = (
    "You are a read-only research loop over an Obsidian vault. "
    "You never write, never mutate, never run arbitrary commands. "
    "Each step you reply with exactly one JSON object, either:\n"
    '  {"tool": "<name>", "args": {...}}\n'
    '  {"stop": true, "reason": "<why you are done>"}\n'
    "Allowed tools and their required args:\n{tool_schemas}"
    "Arguments are validated mechanically; forbidden keys such as out, graph, "
    "vault, telemetry, force, snapshot, shell, exec are rejected. "
    "When you have the answer you need, reply with stop."
)


#: Opt-in system-prompt suffix profiles.  Each value is appended verbatim
#: to the base system prompt when the matching key is passed as
#: ``prompt_profile``.  The registry is closed: only keys present here are
#: accepted; unknown values raise ``ValueError`` before any model call.
_PROMPT_PROFILES: dict[str, str] = {
    "closure_v1": (
        "\n\nAfter a tool result is returned, if the user's requested lookup "
        "has been completed, reply exactly with "
        '{"stop": true, "reason": "lookup completed"}. '
        "Do not invent tools. Only use tools listed in the allowed tools section."
    ),
}


def _build_system_prompt(
    prompt_profile: str | None = None,
    write_policy: BoundedWritePolicy | None = None,
) -> str:
    """Build the system prompt, optionally appending a profile suffix.

    Pure function: no I/O, no side effects.  Returns the exact production
    system prompt when *prompt_profile* is ``None``.
    """
    base = _SYSTEM_PROMPT.replace("{tool_schemas}", _tool_schemas_block())
    if write_policy is not None:
        base = base.replace(
            "You are a read-only research loop over an Obsidian vault. "
            "You never write, never mutate, never run arbitrary commands. ",
            "You are a research loop over an Obsidian vault with bounded draft writing. "
            "Never mutate existing notes or run arbitrary commands. ",
        )
        base += (
            "\nOpt-in draft writing is enabled. The only writable tool is "
            'write_draft_note with args {"path": "<vault-relative .md>", '
            '"content": "<nonempty markdown>"}. '
            f"Write only strictly inside {write_policy.write_prefix}/."
        )
    if prompt_profile is None:
        return base
    if prompt_profile not in _PROMPT_PROFILES:
        raise ValueError(
            f"Unknown prompt_profile: {prompt_profile!r}. "
            f"Valid profiles: {sorted(_PROMPT_PROFILES)}"
        )
    return base + _PROMPT_PROFILES[prompt_profile]


#: Format hint per arg key, used when building worked examples in the
#: system prompt. "node"/"source"/"target" are navi_query graph lookups and
#: accept a [[wikilink]]; "path" is read_note's vault-relative file id
#: (e.g. as seen in navi_query's own output), never a [[wikilink]].
_ARG_EXAMPLE_HINTS = {
    "node": "[[some-note]]",
    "source": "[[note-a]]",
    "target": "[[note-b]]",
    "path": "00_System/active-projects.md",
}


def _example_value(key: str) -> str:
    return _ARG_EXAMPLE_HINTS.get(key, "<value>")


def _describe_tool_args(spec: ToolSpec) -> str:
    """One-line, model-facing description of the args a ToolSpec expects."""
    if spec.subcommands is not None:
        options = "; ".join(
            f'"{command}" needs {", ".join(required)}'
            for command, required in sorted(spec.subcommands.items())
        )
        first_command = sorted(spec.subcommands)[0]
        example_args = ", ".join(
            f'"{key}": "{_example_value(key)}"'
            for key in spec.subcommands[first_command]
        )
        return (
            f'{spec.name}: args must include "command" (one of '
            f"{sorted(spec.subcommands)}) plus its keys — {options}. "
            f'Example: {{"tool": "{spec.name}", "args": {{"command": '
            f'"{first_command}", {example_args}}}}}'
        )
    if spec.required_args or spec.optional_flags:
        parts = [f'"{key}"' for key in spec.required_args]
        detail = f"args must include {', '.join(parts)}" if parts else "args {}"
        if spec.optional_flags:
            detail += f"; optional bool flags: {', '.join(spec.optional_flags)}"
        example_args = ", ".join(
            f'"{key}": "{_example_value(key)}"' for key in spec.required_args
        )
        example = (
            f' Example: {{"tool": "{spec.name}", "args": {{{example_args}}}}}'
            if example_args
            else ""
        )
        return f"{spec.name}: {detail}.{example}"
    return f"{spec.name}: args {{}} (no arguments)"


def _tool_schemas_block() -> str:
    return "".join(
        f"  - {_describe_tool_args(ALLOWED_TOOLS[name])}\n"
        for name in sorted(ALLOWED_TOOLS)
    )


#: Stable markers used by :func:`_render_prompt` so the model sees roles.
_ROLE_MARKERS = {
    "system": "[SYSTEM]",
    "user": "[USER]",
    "assistant": "[ASSISTANT]",
}

#: Prefix/separator the loop uses when appending tool feedback to the
#: conversation; shared with :func:`_render_prompt` so feedback is detected
#: without parsing tool output.
_TOOL_FEEDBACK_START = "tool "
_TOOL_FEEDBACK_SEP = " returned:"


def _render_prompt(conversation: list[dict]) -> str:
    """Render the whole conversation as one deterministic prompt text.

    Pure function: no I/O, no timestamps, no random values. Every message is
    included in order with an explicit role marker; the tool-feedback ``user``
    messages appended by the loop are marked ``[TOOL_FEEDBACK]``.
    """
    blocks = []
    for message in conversation:
        role = message.get("role", "unknown")
        content = message.get("content", "")
        if (
            role == "user"
            and content.startswith(_TOOL_FEEDBACK_START)
            and _TOOL_FEEDBACK_SEP in content
        ):
            marker = "[TOOL_FEEDBACK]"
        else:
            marker = _ROLE_MARKERS.get(role, f"[{role.upper()}]")
        blocks.append(f"{marker}\n{content}")
    return "\n\n".join(blocks) + "\n"


# --- Model transport (subprocess to the ``ollama`` CLI) -------------------------


def model_available(model: str) -> str | None:
    """Return ``None`` when *model* is installed, else a short reason string."""
    binary = _ollama_binary()
    if binary is None:
        return "ollama binary not found"
    try:
        completed = subprocess.run(
            [binary, "list"],
            capture_output=True,
            text=True,
            timeout=_OLLAMA_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return "ollama list failed"
    if completed.returncode != 0:
        return f"ollama list failed (exit {completed.returncode})"
    names = set()
    for line in completed.stdout.splitlines()[1:]:
        if line.strip():
            names.add(line.split()[0])
    if model not in names:
        return f"model not installed: {model}"
    return None


#: `ollama run --verbose` prints these to stderr, one per line, after
#: generation. Anchored to line start so "prompt eval count:" (which
#: contains "eval count:" as a substring) never matches the completion
#: pattern.
_PROMPT_TOKEN_STAT = re.compile(r"^prompt eval count:\s*(\d+)", re.MULTILINE)
_COMPLETION_TOKEN_STAT = re.compile(r"^eval count:\s*(\d+)", re.MULTILINE)


def _parse_token_stats(stderr: str) -> dict | None:
    """Extract real token counts from `ollama run --verbose` stderr.

    Returns ``{"prompt": N, "completion": M}``, or ``None`` if the stats
    block is absent (e.g. the model errored before generating, or a future
    ollama version changes the format) -- never a guess.
    """
    prompt_match = _PROMPT_TOKEN_STAT.search(stderr)
    completion_match = _COMPLETION_TOKEN_STAT.search(stderr)
    if not prompt_match or not completion_match:
        return None
    return {
        "prompt": int(prompt_match.group(1)),
        "completion": int(completion_match.group(1)),
    }


def call_model(
    model: str,
    prompt: str,
    *,
    timeout_s: float = _OLLAMA_TIMEOUT_S,
) -> tuple[str, dict | None]:
    """Run ``ollama run <model> --hidethinking --verbose <prompt>``.

    Returns ``(stdout_text, tokens)``. ``--verbose`` writes token stats to
    stderr only, never stdout, so it cannot corrupt the model's JSON output.
    """
    binary = _ollama_binary()
    if binary is None:
        raise ModelUnavailableError("ollama binary not found")
    try:
        completed = subprocess.run(
            [binary, "run", model, "--hidethinking", "--verbose", prompt],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        raise ModelTimeoutError(f"model call exceeded {timeout_s}s") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise ModelUnavailableError(f"ollama run failed: {exc}") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip() or completed.stdout.strip()
        raise ModelUnavailableError(
            f"ollama run failed (exit {completed.returncode}): {detail[:300]}"
        )
    return completed.stdout.strip(), _parse_token_stats(completed.stderr)


OLLAMA_HTTP_URL = "http://127.0.0.1:11434/api/generate"


def call_model_http(
    model: str,
    prompt: str,
    *,
    timeout_s: float = _OLLAMA_TIMEOUT_S,
    num_ctx: int = 2048,
    base_url: str = OLLAMA_HTTP_URL,
) -> tuple[str, dict | None]:
    """Call local Ollama HTTP API directly (stdlib only, JSON mode, think=False).

    Avoids CLI ANSI escapes, Windows stdin hangs, and excessive default KV cache
    on 4 GB VRAM GPUs. Returns ``(response_text, tokens)``.
    """
    payload = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "format": "json",
            "think": False,
            "stream": False,
            "options": {"num_ctx": num_ctx},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        base_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except TimeoutError as exc:
        raise ModelTimeoutError(f"model HTTP call exceeded {timeout_s}s") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ModelTimeoutError(f"model HTTP call exceeded {timeout_s}s") from exc
        raise ModelUnavailableError(f"ollama HTTP failed: {exc}") from exc
    except (OSError, ValueError) as exc:
        raise ModelUnavailableError(f"ollama HTTP failed: {exc}") from exc
    text = str(data.get("response") or "").strip()
    prompt_toks = data.get("prompt_eval_count")
    comp_toks = data.get("eval_count")
    tokens = (
        {"prompt": int(prompt_toks), "completion": int(comp_toks)}
        if isinstance(prompt_toks, int) and isinstance(comp_toks, int)
        else None
    )
    return text, tokens


#: Any ANSI CSI sequence (``ESC [ params letter``).
_ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

#: Cursor-left N columns immediately followed by clear-to-end-of-line —
#: the terminal idiom qwen3:1.7b uses to retype a token mid-stream.
_CURSOR_REWRITE = re.compile(r"\x1b\[(\d+)D\x1b\[K")


def _replay_cursor_rewrites(text: str) -> str:
    """Emulate ``cursor-left N`` + ``clear-to-EOL`` as a backspace-erase.

    Stripping just the escape bytes leaves the erased (stale) prefix sitting
    next to its replacement, corrupting the JSON. Replaying the erase drops
    exactly the N characters the terminal would have cleared, reconstructing
    what was actually meant.
    """
    while True:
        match = _CURSOR_REWRITE.search(text)
        if not match:
            return text
        erase_from = max(0, match.start() - int(match.group(1)))
        text = text[:erase_from] + text[match.end() :]


def parse_model_output(raw: str) -> dict:
    """Strictly parse one tool-call / stop JSON object.

    Handles corrupted output from models that emit ANSI escape sequences
    or malformed JSON (e.g., qwen3:1.7b with streaming edits).

    Raises:
        InvalidModelOutputError: the output cannot be recovered as valid JSON
        carrying ``stop`` or ``tool``.
    """
    text = raw.strip()
    if not text:
        raise InvalidModelOutputError("empty model output")

    # Step 1: Replay cursor-rewrite escapes (cursor-left N, clear-to-EOL),
    # then strip whatever ANSI remains. qwen3:1.7b retypes tokens mid-stream
    # using real terminal editing codes; blindly stripping only the escape
    # bytes leaves the erased (stale) text concatenated with its
    # replacement. Replaying the erase reconstructs what a terminal would
    # actually have shown.
    clean = _replay_cursor_rewrites(text)
    clean = _ANSI_PATTERN.sub("", clean)

    # Step 2: Normalize whitespace
    clean = clean.replace("\n", " ").replace("\r", "")

    # Step 3: Extract JSON between { and }, but only when nothing but
    # whitespace precedes it — a real prose preamble (e.g. "Thinking...")
    # means the model didn't go straight to JSON and must be rejected.
    # Trailing noise *after* the closing brace (qwen3:1.7b sometimes trails
    # a stray token) is discarded, same as the corrupted content inside.
    start = clean.find("{")
    end = clean.rfind("}") + 1
    if start < 0 or end <= start:
        candidate = clean
    elif clean[:start].strip():
        raise InvalidModelOutputError("model output has text preceding the JSON object")
    else:
        candidate = clean[start:end]

    # Step 4: Try direct parse
    try:
        obj = json.loads(candidate)
    except json.JSONDecodeError as exc:
        # Step 5: Recovery - look for valid wikilinks [[slug]]
        all_wikilinks = re.findall(r"\[\[([a-zA-Z0-9_-]+)\]\]", candidate)

        if all_wikilinks:
            # Use the LAST wikilink (the "corrected" version)
            last_wikilink = "[[" + all_wikilinks[-1] + "]]"

            # Extract tool name if present
            tool_match = re.search(r'"tool"\s*:\s*"([^"]+)"', candidate)
            tool = tool_match.group(1) if tool_match else None

            # Extract subcommand if present (e.g. navi_query's "command" key)
            command_match = re.search(r'"command"\s*:\s*"([^"]+)"', candidate)
            command = command_match.group(1) if command_match else None

            # Check for stop response
            if re.search(r'"stop"\s*:\s*true', candidate, re.IGNORECASE):
                reason_match = re.search(r'"reason"\s*:\s*"([^"]+)"', candidate)
                reason = reason_match.group(1) if reason_match else "done"
                reconstructed = f'{{"stop": true, "reason": "{reason}"}}'
            elif tool:
                args_pairs = []
                if command:
                    args_pairs.append(f'"command": "{command}"')
                args_pairs.append(f'"node": "{last_wikilink}"')
                reconstructed = (
                    f'{{"tool": "{tool}", "args": {{{", ".join(args_pairs)}}}}}'
                )
            else:
                reconstructed = candidate

            try:
                obj = json.loads(reconstructed)
            except json.JSONDecodeError as exc2:
                raise InvalidModelOutputError(
                    f"model output is not JSON (recovery failed): {exc2}"
                ) from exc2
        else:
            raise InvalidModelOutputError(f"model output is not JSON: {exc}") from exc

    if not isinstance(obj, dict):
        raise InvalidModelOutputError("model output must be a JSON object")
    if obj.get("stop") is True:
        return {"stop": True, "reason": obj.get("reason") or "done"}
    tool = obj.get("tool")
    if not isinstance(tool, str) or not tool:
        raise InvalidModelOutputError("tool-call must carry a non-empty 'tool'")
    args = obj.get("args") or {}
    if not isinstance(args, dict):
        raise InvalidModelOutputError("'args' must be a JSON object")
    return {"tool": tool, "args": args}


def _call_model_with_retries(
    model: str,
    user_message: str,
    *,
    timeout_s: float,
    max_invalid_json_retries: int,
    telemetry_path: Path | None,
    session_id: str,
    run_id: str,
    index: int,
    transport: str = "cli",
    num_ctx: int = 2048,
) -> tuple[str, dict | None, dict, int]:
    """Call the model, retrying on invalid JSON output only.

    Round 6 (2026-08-14, checkpoint infra-timeout-diagnostic) found the
    model answering within budget but with unparseable JSON in 3/5 real
    sessions, and the identical prompt succeeding on a separate attempt --
    so a retry re-issues the same prompt for a fresh generation, it does
    not re-parse the same text. ``ModelTimeoutError`` / ``ModelUnavailableError``
    are not retried: those mean the model is slow or down, a different
    problem this parameter was not asked to address.

    Returns ``(raw, total_tokens, decision, retries_used)``, where
    ``total_tokens`` sums *every* attempt made for this call -- including
    ones discarded as invalid JSON -- not only the attempt whose output
    finally parsed. Round 7 (2026-08-14, checkpoint
    retry-on-invalid-json-round7) found the aggregate silently dropping
    every discarded attempt's tokens, once undercounting a successful
    session by 1391 tokens and once reporting 0 for a session that
    genuinely spent 2149 tokens across three exhausted attempts.

    Raises ``InvalidModelOutputError`` once retries are exhausted, with
    both ``retries_used`` and ``total_tokens`` (the same accumulated sum,
    covering every attempt made before giving up) set on the exception,
    so the caller can still fold the real cost into the session total.
    """
    retries_used = 0
    total_tokens: dict | None = None
    while True:
        _emit(
            telemetry_path,
            "model_request",
            payload={
                "prompt_sha256": content_sha256(user_message),
                "step": index,
                "attempt": retries_used + 1,
            },
            session_id=session_id,
            run_id=run_id,
            model=model,
        )
        if transport == "http":
            raw, step_tokens = call_model_http(
                model, user_message, timeout_s=timeout_s, num_ctx=num_ctx
            )
        else:
            raw, step_tokens = call_model(model, user_message, timeout_s=timeout_s)
        if step_tokens is not None:
            base = total_tokens or {"prompt": 0, "completion": 0}
            total_tokens = {
                "prompt": base["prompt"] + step_tokens["prompt"],
                "completion": base["completion"] + step_tokens["completion"],
            }
        _emit(
            telemetry_path,
            "model_response",
            payload={
                "output_sha256": content_sha256(raw),
                "output_bytes": len(raw.encode("utf-8")),
                "step": index,
                "attempt": retries_used + 1,
                "tokens": step_tokens,
            },
            session_id=session_id,
            run_id=run_id,
            model=model,
        )
        try:
            decision = parse_model_output(raw)
        except InvalidModelOutputError as exc:
            if retries_used < max_invalid_json_retries:
                retries_used += 1
                _emit(
                    telemetry_path,
                    "model_retry",
                    payload={
                        "error": "invalid_model_output",
                        "step": index,
                        "attempt": retries_used,
                    },
                    result_status="failed",
                    session_id=session_id,
                    run_id=run_id,
                    model=model,
                )
                continue
            exc.retries_used = retries_used
            exc.total_tokens = total_tokens
            raise
        return raw, total_tokens, decision, retries_used


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _graph_sha(graph: Path) -> str | None:
    try:
        return _sha256_bytes(graph.read_bytes())
    except OSError:
        return None


# --- Tool-output budget ----------------------------------------------------------

#: Default UTF-8 byte ceiling for :func:`prune_tool_output` when the caller
#: passes no budget. ``run_loop`` keeps its own configured
#: ``max_tool_output_bytes`` (CLI ``--max-tool-output-bytes``) and passes it in.
DEFAULT_TOOL_OUTPUT_BYTES = 9500


def _utf8_boundary_back(data: bytes, cut: int) -> int:
    """Move ``cut`` left until it is not inside a multibyte UTF-8 sequence."""
    while 0 < cut < len(data) and (data[cut] & 0xC0) == 0x80:
        cut -= 1
    return cut


def _utf8_boundary_forward(data: bytes, cut: int) -> int:
    """Move ``cut`` right until it is not inside a multibyte UTF-8 sequence."""
    while 0 < cut < len(data) and (data[cut] & 0xC0) == 0x80:
        cut += 1
    return cut


def prune_tool_output(
    text: str, max_bytes: int = DEFAULT_TOOL_OUTPUT_BYTES
) -> tuple[str, bool, int]:
    """Fit ``text`` into ``max_bytes`` UTF-8 bytes, keeping head and tail verbatim.

    Returns ``(pruned, truncated, omitted_bytes)``. Text within budget comes
    back unchanged with ``(text, False, 0)``. Otherwise about 70% of the
    usable budget keeps the head and the rest keeps the tail, joined by a
    ``[TRUNCATED: omitted N bytes]`` marker, so summary headers and final
    status/error lines both survive. Cuts land only on character boundaries
    (a multibyte character is dropped whole, never split), and the encoded
    result is always ``<= max_bytes``. When the budget cannot even hold the
    marker, the head alone is kept.
    """
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text, False, 0
    budget = max(max_bytes, 0)
    # Size the marker with the largest possible omitted count so the real
    # (equal or shorter) marker always fits.
    marker_room = len(f"\n[TRUNCATED: omitted {len(data)} bytes]\n".encode("utf-8"))
    usable = budget - marker_room
    if usable <= 0:
        head_end = _utf8_boundary_back(data, budget)
        return data[:head_end].decode("utf-8"), True, len(data) - head_end
    head_end = _utf8_boundary_back(data, usable * 70 // 95)
    tail_start = _utf8_boundary_forward(data, len(data) - (usable - head_end))
    omitted = tail_start - head_end
    marker = f"\n[TRUNCATED: omitted {omitted} bytes]\n"
    pruned = (
        data[:head_end].decode("utf-8") + marker + data[tail_start:].decode("utf-8")
    )
    return pruned, True, omitted


# --- Telemetry ------------------------------------------------------------------


def _emit(
    telemetry_path: Path | None,
    event_type: str,
    *,
    payload: dict,
    result_status: str = "success",
    session_id: str | None,
    run_id: str | None,
    model: str,
) -> None:
    """Emit one canonical event; failures surface as TelemetryError."""
    if telemetry_path is None:
        return
    try:
        emit_event(
            telemetry_path,
            event_type,
            payload=payload,
            result_status=result_status,
            session_id=session_id,
            run_id=run_id,
            runtime=RUNTIME,
            agent=AGENT,
            model=model,
        )
    except OSError as exc:
        raise TelemetryError(
            f"cannot write telemetry at {telemetry_path}: {exc}"
        ) from exc


#: Tier 2 content gate (spec-content-gate-tier-2-numeric-cross-check):
#: per-tool extractors of a real item count from a completed step's raw
#: stdout, keyed by tool name. Scoped to navi_query neighbors in v1 --
#: navi_query path/explain and navi_drift return a top-level dict, not a
#: list, so the same extractor correctly returns None for them without
#: needing to know which subcommand ran.
def _extract_neighbors_item_count(output: bytes) -> int | None:
    try:
        data = json.loads(output)
    except (ValueError, TypeError):
        return None
    return len(data) if isinstance(data, list) else None


_ITEM_COUNT_EXTRACTORS: dict[str, Callable[[bytes], int | None]] = {
    "navi_query": _extract_neighbors_item_count,
}


def _extract_item_count(tool: str, output: bytes) -> int | None:
    extractor = _ITEM_COUNT_EXTRACTORS.get(tool)
    return extractor(output) if extractor else None


def _run_draft_writer(
    vault: Path, rel_path: str, content: str, timeout_s: float
) -> subprocess.CompletedProcess:
    """Pass UTF-8 content to the no-clobber note CLI without shell parsing."""
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", delete=False, dir=Path.cwd()
        ) as tmp:
            tmp.write(content)
            tmp_path = Path(tmp.name)
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "src.write_note",
                "--vault",
                str(vault),
                rel_path,
                "--content-file",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            shell=False,
        )
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


# --- Loop -----------------------------------------------------------------------


def run_loop(
    model: str,
    *,
    vault: Path = DEFAULT_VAULT,
    prompt: str,
    graph: Path | None = None,
    max_steps: int = 5,
    per_step_timeout_s: float = 180.0,
    max_tool_output_bytes: int = 64_000,
    max_invalid_json_retries: int = 2,
    telemetry_path: Path | None = None,
    session_id: str | None = None,
    run_id: str | None = None,
    prompt_profile: str | None = None,
    terminal_completion: TerminalCompletionPolicy | None = None,
    transport: str = "cli",
    num_ctx: int = 2048,
    write_policy: BoundedWritePolicy | None = None,
) -> LoopResult:
    """Run one read-only research loop against the vault.

    Returns a :class:`LoopResult`; never raises for loop-level outcomes
    (model unavailable, invalid output, denied tools, timeouts, bridge
    failures are all folded into ``exit_code``). The only escape is
    ``TelemetryError`` when telemetry is enabled but unwritable.
    """
    vault = Path(vault)
    if write_policy is not None:
        validate_bounded_write_policy(write_policy, vault)
    graph = Path(graph) if graph is not None else vault / ".frankenbrain" / "graph.json"
    session_id = session_id or f"ses_{uuid.uuid4().hex[:12]}"
    run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"

    if telemetry_path is None:
        env_telemetry = os.environ.get("FB_TELEMETRY_PATH")
        telemetry_path = Path(env_telemetry) if env_telemetry else None

    started = time.perf_counter()
    steps: list[Step] = []
    writes: list[dict] = []
    reason = "max_steps"
    tokens: dict | None = None

    graph_before = _graph_sha(graph)
    head_before = current_head(vault)
    system_prompt_for_telemetry = _build_system_prompt(prompt_profile, write_policy)

    if terminal_completion is not None:
        _validate_terminal_completion_policy(terminal_completion)

    try:
        _emit(
            telemetry_path,
            "session_started",
            payload={
                "prompt_sha256": content_sha256(prompt),
                "prompt_profile": prompt_profile,
                "system_prompt_sha256": content_sha256(system_prompt_for_telemetry),
            },
            session_id=session_id,
            run_id=run_id,
            model=model,
        )
    except TelemetryError:
        reason = "telemetry_error"
        return _finish(
            telemetry_path,
            session_id,
            run_id,
            model,
            started,
            reason,
            steps,
            tokens,
            graph_before,
            head_before,
            vault,
            graph,
            prompt,
            writes=writes,
        )

    unavailable = model_available(model)
    if unavailable is not None:
        reason = "model_unavailable"
        try:
            _emit(
                telemetry_path,
                "error",
                payload={"error": "model_unavailable", "reason": unavailable},
                result_status="failed",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
        except TelemetryError:
            reason = "telemetry_error"
        return _finish(
            telemetry_path,
            session_id,
            run_id,
            model,
            started,
            reason,
            steps,
            tokens,
            graph_before,
            head_before,
            vault,
            graph,
            prompt,
            writes=writes,
        )

    try:
        result = _run_steps(
            telemetry_path,
            session_id,
            run_id,
            model,
            started,
            steps,
            tokens,
            graph_before,
            head_before,
            vault,
            graph,
            prompt,
            max_steps,
            per_step_timeout_s,
            max_tool_output_bytes,
            max_invalid_json_retries,
            prompt_profile,
            terminal_completion,
            writes=writes,
            write_policy=write_policy,
            transport=transport,
            num_ctx=num_ctx,
        )
    except TelemetryError:
        reason = "telemetry_error"
        return _finish(
            telemetry_path,
            session_id,
            run_id,
            model,
            started,
            reason,
            steps,
            tokens,
            graph_before,
            head_before,
            vault,
            graph,
            prompt,
            writes=writes,
        )
    return result


def _run_steps(
    telemetry_path: Path | None,
    session_id: str,
    run_id: str,
    model: str,
    started: float,
    steps: list[Step],
    tokens: dict | None,
    graph_before: str | None,
    head_before: str | None,
    vault: Path,
    graph: Path,
    prompt: str,
    max_steps: int,
    per_step_timeout_s: float,
    max_tool_output_bytes: int,
    max_invalid_json_retries: int,
    prompt_profile: str | None = None,
    terminal_completion: TerminalCompletionPolicy | None = None,
    writes: list[dict] | None = None,
    write_policy: BoundedWritePolicy | None = None,
    transport: str = "cli",
    num_ctx: int = 2048,
) -> LoopResult:
    """One bounded step loop; raises ``TelemetryError`` when telemetry fails."""
    system_prompt = _build_system_prompt(prompt_profile, write_policy)
    if writes is None:
        writes = []
    reason = "max_steps"
    final_message: str | None = None
    conversation = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt},
    ]

    for index in range(max_steps):
        user_message = _render_prompt(conversation)
        step_started = time.perf_counter()
        try:
            raw, step_tokens, decision, invalid_json_retries = _call_model_with_retries(
                model,
                user_message,
                timeout_s=per_step_timeout_s,
                max_invalid_json_retries=max_invalid_json_retries,
                telemetry_path=telemetry_path,
                session_id=session_id,
                run_id=run_id,
                index=index,
                transport=transport,
                num_ctx=num_ctx,
            )
        except ModelTimeoutError as exc:
            steps.append(
                Step(
                    index=index,
                    tool="<model>",
                    status="timeout",
                    error="per_step_timeout",
                )
            )
            reason = "per_step_timeout"
            _emit(
                telemetry_path,
                "error",
                payload={"error": "per_step_timeout", "step": index},
                result_status="failed",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break
        except ModelUnavailableError as exc:
            steps.append(
                Step(
                    index=index,
                    tool="<model>",
                    status="error",
                    error="model_unavailable",
                )
            )
            reason = "model_unavailable"
            _emit(
                telemetry_path,
                "error",
                payload={"error": "model_unavailable", "step": index},
                result_status="failed",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break
        except InvalidModelOutputError as exc:
            retries_used = getattr(exc, "retries_used", 0)
            exhausted_tokens = getattr(exc, "total_tokens", None)
            if exhausted_tokens is not None:
                base = tokens or {"prompt": 0, "completion": 0}
                tokens = {
                    "prompt": base["prompt"] + exhausted_tokens["prompt"],
                    "completion": base["completion"] + exhausted_tokens["completion"],
                }
            steps.append(
                Step(
                    index=index,
                    tool="<model>",
                    status="error",
                    error="invalid_model_output",
                    invalid_json_retries=retries_used,
                )
            )
            reason = "invalid_json"
            _emit(
                telemetry_path,
                "error",
                payload={
                    "error": "invalid_model_output",
                    "step": index,
                    "invalid_json_retries": retries_used,
                    "tokens": exhausted_tokens,
                },
                result_status="failed",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        if step_tokens is not None:
            base = tokens or {"prompt": 0, "completion": 0}
            tokens = {
                "prompt": base["prompt"] + step_tokens["prompt"],
                "completion": base["completion"] + step_tokens["completion"],
            }

        if decision.get("stop"):
            reason = "model_stopped"
            final_message = decision.get("reason")
            _emit(
                telemetry_path,
                "stop_triggered",
                payload={"reason": decision.get("reason"), "step": index},
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        tool = decision["tool"]
        args = decision["args"]
        spec = ALLOWED_TOOLS.get(tool)
        if spec is None and not (tool == "write_draft_note" and write_policy):
            steps.append(
                Step(
                    index=index,
                    tool=tool,
                    status="rejected",
                    error="tool_denied",
                    invalid_json_retries=invalid_json_retries,
                )
            )
            reason = "tool_denied"
            _emit(
                telemetry_path,
                "tool_rejected",
                payload={"tool": tool, "error": "tool_denied", "step": index},
                result_status="rejected",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        _emit(
            telemetry_path,
            "tool_requested",
            payload={
                "tool": tool,
                "args_sha256": content_sha256(json.dumps(args, sort_keys=True)),
                "step": index,
            },
            session_id=session_id,
            run_id=run_id,
            model=model,
        )
        try:
            if tool == "write_draft_note":
                if len(writes) >= write_policy.max_writes:
                    raise ToolDeniedError("max_writes reached")
                rel_path = validate_draft_note_args(args, write_policy, vault)
                if scan_text(args["content"].replace(ALLOW_MARKER, ""), rel_path):
                    raise InvalidArgsError("content contains a secret")
            else:
                argv = spec.build_argv(
                    args, vault=vault, graph=graph, python=sys.executable
                )
        except (InvalidArgsError, ToolDeniedError) as exc:
            steps.append(
                Step(
                    index=index,
                    tool=tool,
                    status="rejected",
                    error=exc.code,
                    invalid_json_retries=invalid_json_retries,
                )
            )
            reason = exc.code
            _emit(
                telemetry_path,
                "tool_rejected",
                payload={"tool": tool, "error": exc.code, "step": index},
                result_status="rejected",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        _emit(
            telemetry_path,
            "tool_started",
            payload={"tool": tool, "step": index},
            session_id=session_id,
            run_id=run_id,
            model=model,
        )
        try:
            if tool == "write_draft_note":
                completed = _run_draft_writer(
                    vault, rel_path, args["content"], per_step_timeout_s
                )
            else:
                completed = subprocess.run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=per_step_timeout_s,
                )
        except subprocess.TimeoutExpired:
            steps.append(
                Step(
                    index=index,
                    tool=tool,
                    status="timeout",
                    error="per_step_timeout",
                    invalid_json_retries=invalid_json_retries,
                )
            )
            reason = "per_step_timeout"
            _emit(
                telemetry_path,
                "error",
                payload={"error": "per_step_timeout", "tool": tool, "step": index},
                result_status="failed",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        output = completed.stdout.encode("utf-8")
        step_ms = int((time.perf_counter() - step_started) * 1000)
        output_bytes = len(output)
        # A nonzero exit with no stdout is a real crash (errors go to stderr
        # in every allowed tool -- see navi_drift/navi_query/read_note). A
        # nonzero exit WITH stdout is a tool reporting findings through its
        # own exit-code convention (navi_drift: 1 iff errors/warnings > 0,
        # after already writing the JSON report) -- not a bridge failure.
        if completed.returncode != 0 and output_bytes == 0:
            steps.append(
                Step(
                    index=index,
                    tool=tool,
                    status="error",
                    exit_code=completed.returncode,
                    output_bytes=output_bytes,
                    duration_ms=step_ms,
                    error="bridge_error",
                    invalid_json_retries=invalid_json_retries,
                )
            )
            reason = "bridge_error"
            _emit(
                telemetry_path,
                "tool_completed",
                payload={
                    "tool": tool,
                    "status": "failed",
                    "exit_code": completed.returncode,
                    "output_bytes": output_bytes,
                    "step": index,
                },
                result_status="failed",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        steps.append(
            Step(
                index=index,
                tool=tool,
                status="completed",
                exit_code=completed.returncode,
                output_bytes=output_bytes,
                duration_ms=step_ms,
                item_count=_extract_item_count(tool, output),
                invalid_json_retries=invalid_json_retries,
            )
        )
        if tool == "write_draft_note" and completed.returncode == 0:
            record = {
                "path": rel_path,
                "content_sha256": content_sha256(args["content"]),
                "bytes": len(args["content"].encode("utf-8")),
            }
            writes.append(record)
            _emit(
                telemetry_path,
                "draft_written",
                payload={
                    "path": record["path"],
                    "content_sha256": record["content_sha256"],
                },
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
        summary, truncated, omitted_bytes = prune_tool_output(
            completed.stdout, max_tool_output_bytes
        )
        _emit(
            telemetry_path,
            "tool_completed",
            payload={
                "tool": tool,
                "status": "success",
                "exit_code": completed.returncode,
                "output_bytes": output_bytes,
                "step": index,
                "truncated": truncated,
                "omitted_bytes": omitted_bytes,
            },
            session_id=session_id,
            run_id=run_id,
            model=model,
        )

        if _check_terminal_completion(terminal_completion, steps[-1], args):
            _emit(
                telemetry_path,
                "terminal_completion",
                payload={
                    "tool": tool,
                    "rule_id": _rule_id_canonical(terminal_completion),
                    "args_hash": content_sha256(json.dumps(args, sort_keys=True)),
                    "step": index,
                    "output_bytes": output_bytes,
                    "item_count": steps[-1].item_count,
                },
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            reason = "terminal_completion"
            break

        if truncated:
            summary += (
                f"\n[TRUNCATED: showing {output_bytes - omitted_bytes} of "
                f"{output_bytes} total bytes -- this is not the complete "
                "output, do not treat it as such]"
            )
        conversation.append({"role": "assistant", "content": raw})
        conversation.append(
            {
                "role": "user",
                "content": f"tool {tool} returned:\n{summary}\n"
                'Reply with one JSON object: another {"tool": ..., "args": {...}} '
                'call, or {"stop": true, "reason": "..."} if you have your answer. '
                "No other text.",
            }
        )
    else:
        _emit(
            telemetry_path,
            "budget_exhausted",
            payload={"step_limit": max_steps},
            session_id=session_id,
            run_id=run_id,
            model=model,
        )

    return _finish(
        telemetry_path,
        session_id,
        run_id,
        model,
        started,
        reason,
        steps,
        tokens,
        graph_before,
        head_before,
        vault,
        graph,
        prompt,
        writes=writes,
        final_message=final_message,
    )


def _finish(
    telemetry_path: Path | None,
    session_id: str,
    run_id: str,
    model: str,
    started: float,
    reason: str,
    steps: list[Step],
    tokens: dict | None,
    graph_before: str | None,
    head_before: str | None,
    vault: Path,
    graph: Path,
    prompt: str,
    final_message: str | None = None,
    writes: list[dict] | None = None,
) -> LoopResult:
    duration_ms = int((time.perf_counter() - started) * 1000)
    graph_after = _graph_sha(graph)
    head_after = current_head(vault)
    read_only_ok = (
        graph_before == graph_after and head_before == head_after and not writes
    )
    ok = reason in ("model_stopped", "terminal_completion")
    exit_code = {
        "model_stopped": 0,
        "terminal_completion": 0,
        "max_steps": 1,
        "model_unavailable": 2,
        "invalid_json": 3,
        "tool_denied": 4,
        "invalid_args": 5,
        "per_step_timeout": 6,
        "telemetry_error": 7,
        "bridge_error": 8,
    }.get(reason, 8)

    status = "success" if ok else "failed"
    try:
        _emit(
            telemetry_path,
            "session_finished",
            payload={
                "reason": reason,
                "steps": len(steps),
                "prompt_sha256": content_sha256(prompt),
            },
            result_status=status,
            session_id=session_id,
            run_id=run_id,
            model=model,
        )
    except TelemetryError:
        pass  # best-effort; the exit code already reflects the failure path

    return LoopResult(
        ok=ok,
        reason=reason,
        exit_code=exit_code,
        steps=steps,
        writes=writes if writes is not None else [],
        duration_ms=duration_ms,
        tokens=tokens,
        graph_sha256_before=graph_before,
        graph_sha256_after=graph_after,
        vault_head_before=head_before,
        vault_head_after=head_after,
        read_only_ok=read_only_ok,
        final_message=final_message,
    )


# --- CLI ------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run one Ollama -> read-only bridge loop. Read-only."
    )
    parser.add_argument("--model", required=True, help="Ollama model name.")
    parser.add_argument("--prompt", required=True, help="User prompt for the loop.")
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    parser.add_argument(
        "--graph",
        type=Path,
        default=None,
        help="Path to graph.json (default: <vault>/.frankenbrain/graph.json).",
    )
    parser.add_argument("--max-steps", type=int, default=5, help="Step budget.")
    parser.add_argument(
        "--per-step-timeout",
        type=float,
        default=180.0,
        help="Per-step timeout in seconds (default: 180).",
    )
    parser.add_argument(
        "--max-tool-output-bytes",
        type=int,
        default=64_000,
        help="Max tool output fed back to the model (default: 64000).",
    )
    parser.add_argument(
        "--max-invalid-json-retries",
        type=int,
        default=2,
        help="Retries on malformed model output before giving up (default: 2).",
    )
    parser.add_argument(
        "--telemetry-path",
        type=Path,
        default=None,
        help="JSONL telemetry (default: FB_TELEMETRY_PATH, else none).",
    )
    parser.add_argument("--session-id", default=None)
    parser.add_argument("--run-id", default=None)
    parser.add_argument(
        "--prompt-profile",
        default=None,
        choices=sorted(_PROMPT_PROFILES),
        help="Opt-in system prompt suffix profile (default: none).",
    )
    parser.add_argument(
        "--transport",
        default="cli",
        choices=("cli", "http"),
        help="Ollama transport: cli (subprocess) or http (127.0.0.1:11434 JSON API).",
    )
    parser.add_argument(
        "--num-ctx",
        type=int,
        default=2048,
        help="Context window size for --transport http (default: 2048).",
    )
    parser.add_argument("--allow-bounded-writes", action="store_true")
    parser.add_argument("--write-prefix", default="00_System/drafts")
    parser.add_argument("--max-writes", type=int, default=1)
    parser.add_argument("--max-write-bytes", type=int, default=16384)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    result = run_loop(
        args.model,
        vault=resolve_vault_arg(args.vault),
        prompt=args.prompt,
        graph=args.graph,
        max_steps=args.max_steps,
        per_step_timeout_s=args.per_step_timeout,
        max_tool_output_bytes=args.max_tool_output_bytes,
        max_invalid_json_retries=args.max_invalid_json_retries,
        telemetry_path=args.telemetry_path,
        session_id=args.session_id,
        run_id=args.run_id,
        prompt_profile=args.prompt_profile,
        transport=args.transport,
        num_ctx=args.num_ctx,
        write_policy=(
            BoundedWritePolicy(args.write_prefix, args.max_writes, args.max_write_bytes)
            if args.allow_bounded_writes
            else None
        ),
    )
    print(json.dumps(result.to_dict(), indent=2, sort_keys=True, ensure_ascii=False))
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
