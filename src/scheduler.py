"""U-SCHED-01: Fase 3 scheduler (spec-scheduler-fase3.md).

Orchestrates a bounded sequence of read-only ``ollama_bridge`` tasks under an
explicit token / task-count / wall-clock budget, with a minimum plausibility
check and a consecutive-failure stop condition. This is the "control 2 +
techo de control 3" piece described in
``05_frankenbrain_global_project_instructions.txt`` SS5 -- it does not by
itself turn on unattended autonomy (Fase 3 stays a decision for the
operator).

Deviation from spec-scheduler-fase3.md SS4, noted here rather than hidden:
the SPEC's prose says the scheduler "invoca ollama_bridge.py como
subproceso". ``ollama_bridge.run_loop`` is already an importable, in-process
function returning a ``LoopResult`` -- calling it directly is simpler than
shelling out and re-parsing JSON, and is what makes this module testable
without a real model. The default runner below wraps ``run_loop`` for
exactly that reason.

Invariants:
- Never writes to the vault. The only tools a task can reach are the ones
  ``ollama_bridge.ALLOWED_TOOLS`` already exposes (deny-by-default, READ
  only) -- this module adds no new write surface.
- ``TaskSpec.allowed_tools`` is informational only in this version: nothing
  here enforces a per-task tool subset, because ``run_loop`` has no
  parameter for that yet. Claiming enforcement that does not exist would be
  the kind of unverified claim SOUL P6 rules out; extending ``run_loop``
  with a real per-call allow-list is out of scope for this change.
- Telemetry always uses the canonical envelope from ``src.telemetry`` --
  no new event types. Plausibility failures, content-check flags, and
  genuine bridge errors are all reported via the existing ``error`` event
  type; budget/task/time ceilings reuse the existing ``budget_exhausted``
  event; a clean finish emits the existing ``stop_triggered`` event.
- The content-correctness gate (Tier 1: checkpoint
  2026-08-14_scheduler-content-correctness; Tier 2: spec
  spec-content-gate-tier-2-numeric-cross-check) is opt-in per task via
  ``TaskSpec.content_checks`` and runs only after the existing length
  floor already passed -- it does not replace ``_is_plausible``, it adds
  a second pass. A task that never sets ``content_checks`` behaves
  exactly as before. Each check in ``_CONTENT_CHECKS`` returns a
  ``PlausibilityResult`` (``ok`` plus an optional ``reason``); the first
  check in declared order to return ``ok=False`` decides.
"""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

try:
    from src._vault import DEFAULT_VAULT
    from src.ollama_bridge import LoopResult, Step, run_loop
    from src.telemetry import emit_event
except ImportError:
    from _vault import DEFAULT_VAULT  # type: ignore[no-redef]
    from ollama_bridge import LoopResult, Step, run_loop  # type: ignore[no-redef]
    from telemetry import emit_event  # type: ignore[no-redef]

RUNTIME = "local-cli"
AGENT = "scheduler"
DEFAULT_MODEL = "qwen3:1.7b"

#: Loop-level reasons that mean the model answered cleanly (even if it hit
#: its own step ceiling) -- anything else is a bridge/model failure to
#: abort the session on, not a stop condition to act on.
_CLEAN_REASONS = {"model_stopped", "max_steps", "terminal_completion"}


@dataclass(frozen=True)
class BudgetSpec:
    """Ceilings for one autonomous session. All are hard limits, checked
    before each task is launched. ``max_tokens`` is additionally checked
    right after every task completes (Ronda 9) -- a single task's own
    retries can exceed the whole budget in one shot, which the pre-task
    check alone cannot see until (or unless) another task follows."""

    max_tokens: int
    max_tasks: int
    max_duration_s: float
    max_consecutive_plausibility_failures: int = 1


@dataclass(frozen=True)
class TaskSpec:
    """One task to hand to the runtime. ``allowed_tools`` is documentary
    only -- see module docstring. ``content_checks`` names zero or more
    content-correctness checks (Tier 1's ``negation_with_data`` /
    ``tiny_output_detailed_claim``, Tier 2's
    ``neighbors_count_consistency`` -- see ``_CONTENT_CHECKS`` below) to
    run on an answer that already passed the length/format plausibility
    floor -- opt-in, empty by default, no behavior change for a TaskSpec
    that never sets it. ``require_tool_invocation`` is a separate,
    structural precondition (checkpoint
    2026-08-16_tool-never-invoked-root-cause-proposal): when True, a
    ``stop`` with zero completed ``Step``s is ``required_tool_not_invoked``
    regardless of content_checks -- opt-in, False by default, no behavior
    change for a TaskSpec that never sets it."""

    task_id: str
    task_type: str
    prompt: str
    allowed_tools: tuple[str, ...] = ()
    min_output_chars: int = 20
    content_checks: tuple[str, ...] = ()
    require_tool_invocation: bool = False
    terminal_contract: str | None = None


@dataclass(frozen=True)
class TaskOutcome:
    task_id: str
    status: (
        str  # "success" | "plausibility_failed" | "content_flagged"
        # | "bridge_error" | "required_tool_not_invoked"
    )
    loop_result: LoopResult
    tokens_used: int


@dataclass(frozen=True)
class PlausibilityResult:
    """Outcome of one Tier 1/Tier 2 content-correctness check: ``ok`` plus,
    when ``ok`` is False, a short human-readable ``reason`` -- surfaced in
    the ``error`` telemetry event's payload so a flagged task says *why*,
    not just *that*."""

    ok: bool
    reason: str | None = None


@dataclass
class SessionResult:
    outcomes: list[TaskOutcome] = field(default_factory=list)
    stop_reason: str = "all_tasks_completed"
    tokens_used: int = 0
    duration_s: float = 0.0
    session_id: str = ""
    run_id: str = ""


Runner = Callable[[TaskSpec], LoopResult]


def _tokens_of(loop_result: LoopResult) -> int:
    tokens = loop_result.tokens or {}
    return int(tokens.get("prompt", 0)) + int(tokens.get("completion", 0))


def _is_plausible(loop_result: LoopResult, task: TaskSpec) -> bool:
    if loop_result.reason not in _CLEAN_REASONS:
        return False
    # Terminal completion contracts prove success via the policy match;
    # final_message is irrelevant because the bridge closed before the
    # model could produce one.
    if loop_result.reason == "terminal_completion":
        return True
    message = (loop_result.final_message or "").strip()
    return len(message) >= task.min_output_chars


def _completed_tool_count(loop_result: LoopResult) -> int:
    return sum(1 for step in loop_result.steps if step.status == "completed")


def _required_tool_invoked(loop_result: LoopResult, task: TaskSpec) -> bool:
    """Structural precondition (checkpoint
    2026-08-16_tool-never-invoked-root-cause-proposal): both real
    'tool never invoked' incidents were a syntactically valid
    ``{"stop": true, ...}`` on step 0 with zero completed tool calls --
    ``ollama_bridge`` never required ``len(steps) > 0`` before accepting
    a stop. Only applies when ``task.require_tool_invocation`` is set;
    rejected/error/timeout steps do not count, matching
    ``_last_completed_step``'s own filter."""
    if not task.require_tool_invocation:
        return True
    return _completed_tool_count(loop_result) > 0


#: Tier 1 content-correctness gate (checkpoint
#: 2026-08-14_scheduler-content-correctness). Both thresholds and both
#: failure shapes below come from real task outcomes, not guesses: round
#: 2's "No directly connected notes found" against 7009 bytes of real
#: navi_query output, and the original Tarea 2's confident wrong answer
#: against 125 bytes of read_note output.
_NEGATION_PATTERNS = (
    re.compile(r"\bno\b[^.]{0,60}\bfound\b", re.IGNORECASE),
    re.compile(r"\bnone\s+found\b", re.IGNORECASE),
    re.compile(r"\bnot\s+found\b", re.IGNORECASE),
)
_NEGATION_MIN_TOOL_OUTPUT_BYTES = 200
_TINY_OUTPUT_MAX_BYTES = 150
_TINY_OUTPUT_DETAILED_CLAIM_MIN_CHARS = 80


def _last_completed_step(loop_result: LoopResult) -> Step | None:
    """The most recent successfully-executed tool call, or None if the
    loop never ran one (e.g. it stopped on step 0 without a tool)."""
    for step in reversed(loop_result.steps):
        if step.status == "completed":
            return step
    return None


def _last_tool_output_bytes(loop_result: LoopResult) -> int:
    step = _last_completed_step(loop_result)
    return step.output_bytes if step else 0


def _flags_negation_with_data(
    loop_result: LoopResult, task: TaskSpec
) -> PlausibilityResult:
    """A categorical 'nothing found' claim is suspicious only when paired
    with a tool output that was not itself near-empty -- a genuine empty
    result should not be flagged just for using the word "no"."""
    message = loop_result.final_message or ""
    if not any(pattern.search(message) for pattern in _NEGATION_PATTERNS):
        return PlausibilityResult(ok=True)
    if _last_tool_output_bytes(loop_result) >= _NEGATION_MIN_TOOL_OUTPUT_BYTES:
        return PlausibilityResult(
            ok=False,
            reason="model claimed nothing found against non-trivial tool output",
        )
    return PlausibilityResult(ok=True)


def _flags_tiny_output_detailed_claim(
    loop_result: LoopResult, task: TaskSpec
) -> PlausibilityResult:
    """The inverse mismatch: a long, specific-sounding answer resting on
    a tool output too small to plausibly contain that much information."""
    message = (loop_result.final_message or "").strip()
    if len(message) < _TINY_OUTPUT_DETAILED_CLAIM_MIN_CHARS:
        return PlausibilityResult(ok=True)
    if _last_tool_output_bytes(loop_result) <= _TINY_OUTPUT_MAX_BYTES:
        return PlausibilityResult(
            ok=False, reason="detailed claim resting on near-empty tool output"
        )
    return PlausibilityResult(ok=True)


#: Tier 2 content-correctness gate
#: ([[spec-content-gate-tier-2-numeric-cross-check]]): a numeric
#: cross-check for navi_query neighbors tasks, comparing a count the
#: model claims in final_message against the real item_count of the
#: last completed tool call (ollama_bridge.Step.item_count). Thresholds
#: come from real task outcomes: round 3's "19" vs. a real 26, and round
#: 4's "4" vs. a real 4 confirming no false positive.
_CLAIMED_COUNT_PATTERN = re.compile(r"\b(\d+)\b")
_VAGUE_QUANTIFIER_MIN_ITEMS = 10
_VAGUE_QUANTIFIERS = ("a few", "several", "some", "a handful of", "pocos", "algunas")


def _last_item_count(loop_result: LoopResult) -> int | None:
    step = _last_completed_step(loop_result)
    return step.item_count if step else None


def _extract_claimed_count(message: str) -> int | None:
    match = _CLAIMED_COUNT_PATTERN.search(message)
    return int(match.group(1)) if match else None


def _has_vague_quantifier(message: str) -> bool:
    lowered = message.lower()
    return any(phrase in lowered for phrase in _VAGUE_QUANTIFIERS)


def content_check_neighbors(
    task: TaskSpec, loop_result: LoopResult
) -> PlausibilityResult:
    """Tier 2: compares a count the model claims in
    ``loop_result.final_message`` against the real ``item_count`` of the
    last completed ``navi_query neighbors`` call. Never invents a
    mismatch when there is nothing comparable -- no ``item_count``
    captured, or no number/hedge word extractable from the message."""
    item_count = _last_item_count(loop_result)
    if item_count is None:
        return PlausibilityResult(ok=True)

    message = loop_result.final_message or ""
    claimed = _extract_claimed_count(message)
    if claimed is not None:
        if claimed != item_count:
            return PlausibilityResult(
                ok=False,
                reason=f"model said {claimed}, tool returned {item_count} items",
            )
        return PlausibilityResult(ok=True)

    if item_count >= _VAGUE_QUANTIFIER_MIN_ITEMS and _has_vague_quantifier(message):
        return PlausibilityResult(
            ok=False,
            reason=f"model implied a small number, tool returned {item_count} items",
        )
    return PlausibilityResult(ok=True)


_CONTENT_CHECKS: dict[str, Callable[[LoopResult, TaskSpec], PlausibilityResult]] = {
    "negation_with_data": _flags_negation_with_data,
    "tiny_output_detailed_claim": _flags_tiny_output_detailed_claim,
    "neighbors_count_consistency": lambda loop_result, task: content_check_neighbors(
        task, loop_result
    ),
}


def _content_check(loop_result: LoopResult, task: TaskSpec) -> PlausibilityResult:
    for name in task.content_checks:
        result = _CONTENT_CHECKS[name](loop_result, task)
        if not result.ok:
            return result
    return PlausibilityResult(ok=True)


def _emit(
    telemetry_path: Path | None,
    event_type: str,
    *,
    payload: dict,
    result_status: str = "success",
    session_id: str,
    run_id: str,
    model: str,
) -> None:
    if telemetry_path is None:
        return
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


def _make_default_runner(
    *,
    model: str,
    vault: Path,
    graph: Path | None,
    telemetry_path: Path | None,
    session_id: str,
    run_id: str,
    per_step_timeout_s: float | None = None,
) -> Runner:
    from src.terminal_contracts import resolve_terminal_contract

    def runner(task: TaskSpec) -> LoopResult:
        extra: dict = {}
        if per_step_timeout_s is not None:
            extra["per_step_timeout_s"] = per_step_timeout_s
        if task.terminal_contract is not None:
            extra["terminal_completion"] = resolve_terminal_contract(
                task.terminal_contract
            )
        return run_loop(
            model,
            vault=vault,
            prompt=task.prompt,
            graph=graph,
            telemetry_path=telemetry_path,
            session_id=session_id,
            run_id=f"{run_id}_{task.task_id}",
            **extra,
        )

    return runner


def run_autonomous_session(
    tasks: list[TaskSpec],
    budget: BudgetSpec,
    *,
    runner: Runner | None = None,
    model: str = DEFAULT_MODEL,
    vault: Path | None = None,
    graph: Path | None = None,
    telemetry_path: Path | None = None,
    session_id: str | None = None,
    run_id: str | None = None,
    per_step_timeout_s: float | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> SessionResult:
    """Run *tasks* in order under *budget*, stopping at the first ceiling.

    Never raises for session-level outcomes -- budget exhaustion,
    plausibility failures, and bridge errors are all folded into
    ``SessionResult.stop_reason``. Never writes to the vault; the only
    contact with durable state is the caller-supplied ``telemetry_path``.

    ``per_step_timeout_s``, when given, overrides ``ollama_bridge.run_loop``'s
    own default for this session (only meaningful with the default runner --
    a caller-supplied ``runner`` ignores it, since it owns that call itself).
    """
    vault = vault if vault is not None else DEFAULT_VAULT
    session_id = session_id or f"ses_{uuid.uuid4().hex[:12]}"
    run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"

    if runner is None:
        runner = _make_default_runner(
            model=model,
            vault=vault,
            graph=graph,
            telemetry_path=telemetry_path,
            session_id=session_id,
            run_id=run_id,
            per_step_timeout_s=per_step_timeout_s,
        )

    _emit(
        telemetry_path,
        "session_started",
        payload={"task_count": len(tasks)},
        session_id=session_id,
        run_id=run_id,
        model=model,
    )

    started = clock()
    outcomes: list[TaskOutcome] = []
    tokens_used = 0
    consecutive_failures = 0
    stop_reason = "all_tasks_completed"

    for index, task in enumerate(tasks):
        if index >= budget.max_tasks:
            stop_reason = "max_tasks"
            _emit(
                telemetry_path,
                "budget_exhausted",
                payload={"reason": "max_tasks", "limit": budget.max_tasks},
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        elapsed = clock() - started
        if elapsed >= budget.max_duration_s:
            stop_reason = "time_exhausted"
            _emit(
                telemetry_path,
                "budget_exhausted",
                payload={
                    "reason": "max_duration_s",
                    "limit": budget.max_duration_s,
                    "used": elapsed,
                },
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        if tokens_used >= budget.max_tokens:
            stop_reason = "budget_exhausted"
            _emit(
                telemetry_path,
                "budget_exhausted",
                payload={
                    "reason": "max_tokens",
                    "limit": budget.max_tokens,
                    "used": tokens_used,
                },
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        loop_result = runner(task)
        task_tokens = _tokens_of(loop_result)
        tokens_used += task_tokens

        content_result = (
            _content_check(loop_result, task) if task.content_checks else None
        )

        if loop_result.reason not in _CLEAN_REASONS:
            status = "bridge_error"
        elif not _required_tool_invoked(loop_result, task):
            status = "required_tool_not_invoked"
        elif not _is_plausible(loop_result, task):
            status = "plausibility_failed"
        elif content_result is not None and not content_result.ok:
            status = "content_flagged"
        else:
            status = "success"

        outcomes.append(
            TaskOutcome(
                task_id=task.task_id,
                status=status,
                loop_result=loop_result,
                tokens_used=task_tokens,
            )
        )

        # Post-task budget check (Ronda 9, checkpoint
        # 2026-08-14_token-accounting-fix-round8): the pre-task check above
        # only ever sees tokens from *prior* tasks, so a single task whose
        # own retries push it past the ceiling was invisible until a next
        # task's pre-check ran -- and never caught at all in a single-task
        # session, exactly what round 8 measured (large-context: 9532
        # tokens against a 6000 budget, stop_reason left as
        # "all_tasks_completed"). Checked here, right after every
        # TaskOutcome, so the overage is caught the moment it happens
        # regardless of whether another task follows.
        if tokens_used > budget.max_tokens:
            stop_reason = "budget_exhausted"
            _emit(
                telemetry_path,
                "budget_exhausted",
                payload={
                    "reason": "max_tokens_post_task",
                    "limit": budget.max_tokens,
                    "used": tokens_used,
                    "task_id": task.task_id,
                },
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        if status == "bridge_error":
            stop_reason = "bridge_error"
            _emit(
                telemetry_path,
                "error",
                payload={
                    "error": "bridge_error",
                    "task_id": task.task_id,
                    "loop_reason": loop_result.reason,
                },
                result_status="failed",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        if status == "required_tool_not_invoked":
            # Hard stop, no retry, same as bridge_error -- a syntactically
            # valid stop with zero completed tool calls is a structural
            # precondition failure, not a heuristic content flag, so it
            # bypasses max_consecutive_plausibility_failures entirely
            # (checkpoint 2026-08-16_tool-never-invoked-root-cause-proposal).
            stop_reason = "required_tool_not_invoked"
            _emit(
                telemetry_path,
                "error",
                payload={
                    "error": "required_tool_not_invoked",
                    "task_id": task.task_id,
                    "reason": (
                        "Task requires at least one completed tool "
                        "invocation; loop completed with zero completed "
                        "tools."
                    ),
                    "completed_tool_count": _completed_tool_count(loop_result),
                },
                result_status="failed",
                session_id=session_id,
                run_id=run_id,
                model=model,
            )
            break

        if status in ("plausibility_failed", "content_flagged"):
            consecutive_failures += 1
            if consecutive_failures >= budget.max_consecutive_plausibility_failures:
                stop_reason = status
                error_payload = {
                    "error": status,
                    "task_id": task.task_id,
                    "consecutive_failures": consecutive_failures,
                }
                if content_result is not None and content_result.reason:
                    error_payload["reason"] = content_result.reason
                _emit(
                    telemetry_path,
                    "error",
                    payload=error_payload,
                    result_status="failed",
                    session_id=session_id,
                    run_id=run_id,
                    model=model,
                )
                break
        else:
            consecutive_failures = 0
    else:
        stop_reason = "all_tasks_completed"

    if stop_reason == "all_tasks_completed":
        _emit(
            telemetry_path,
            "stop_triggered",
            payload={"reason": "all_tasks_completed", "tasks_run": len(outcomes)},
            session_id=session_id,
            run_id=run_id,
            model=model,
        )

    duration_s = clock() - started

    _emit(
        telemetry_path,
        "session_finished",
        payload={
            "stop_reason": stop_reason,
            "tasks_run": len(outcomes),
            "tokens_used": tokens_used,
        },
        session_id=session_id,
        run_id=run_id,
        model=model,
    )

    return SessionResult(
        outcomes=outcomes,
        stop_reason=stop_reason,
        tokens_used=tokens_used,
        duration_s=duration_s,
        session_id=session_id,
        run_id=run_id,
    )
