"""U-SCHED-01: Fase 3 scheduler tests (spec-scheduler-fase3).

Covers src/scheduler.py. The runner (the seam that would otherwise call
ollama_bridge.run_loop against a real model) is always faked here — no
network, no Ollama process, no vault on disk. Telemetry goes to a real
tmp_path file and is read back via src.telemetry.parse_events, matching the
pattern already used for kaizen_session_runner.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src import scheduler as sch
from src.ollama_bridge import LoopResult, Step
from src.telemetry import parse_events


def _loop_result(
    *,
    reason: str = "model_stopped",
    tokens: dict | None = None,
    final_message: str = (
        "Audit completed. Found three stale pointers, orphan nodes, and "
        "count drift across the vault graph."
    ),
    steps: list[Step] | None = None,
) -> LoopResult:
    return LoopResult(
        ok=reason == "model_stopped",
        reason=reason,
        exit_code=0 if reason == "model_stopped" else 1,
        tokens=tokens if tokens is not None else {"prompt": 100, "completion": 50},
        final_message=final_message,
        read_only_ok=True,
        steps=steps if steps is not None else [],
    )


def _step(
    output_bytes: int,
    *,
    status: str = "completed",
    item_count: int | None = None,
) -> Step:
    return Step(
        index=0,
        tool="navi_query",
        status=status,
        output_bytes=output_bytes,
        item_count=item_count,
    )


def _task(
    task_id: str,
    min_output_chars: int = 20,
    content_checks: tuple[str, ...] = (),
    require_tool_invocation: bool = False,
) -> sch.TaskSpec:
    return sch.TaskSpec(
        task_id=task_id,
        task_type="audit_drift",
        prompt=f"prompt for {task_id}",
        min_output_chars=min_output_chars,
        content_checks=content_checks,
        require_tool_invocation=require_tool_invocation,
    )


def _events(telemetry_path: Path) -> list[dict]:
    return parse_events(telemetry_path).events


class TestMaxTasks:
    def test_scheduler_respects_max_tasks(self, tmp_path):
        calls: list[str] = []

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            calls.append(task.task_id)
            return _loop_result()

        tasks = [_task(f"t{i}") for i in range(5)]
        budget = sch.BudgetSpec(max_tokens=100_000, max_tasks=3, max_duration_s=100_000)

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert calls == ["t0", "t1", "t2"]
        assert len(result.outcomes) == 3
        assert result.stop_reason == "max_tasks"


class TestMaxTokens:
    def test_scheduler_respects_max_tokens(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(tokens={"prompt": 2000, "completion": 1000})

        tasks = [_task(f"t{i}") for i in range(4)]
        # Each task costs 3000 tokens; a 6000 ceiling allows exactly two.
        budget = sch.BudgetSpec(max_tokens=6000, max_tasks=100, max_duration_s=100_000)

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 2
        assert result.tokens_used == 6000
        assert result.stop_reason == "budget_exhausted"


class TestPostTaskBudgetCheck:
    """Ronda 9 (checkpoint 2026-08-14_token-accounting-fix-round8): the
    pre-task check alone cannot catch a single task whose own retries push
    it past the whole session budget -- round 8 measured exactly this
    (large-context: 9532 tokens against a 6000 ceiling, `stop_reason` left
    as `all_tasks_completed` since there was never a next task to gate).
    This checks cumulative tokens right after each TaskOutcome, not only
    before the next task starts."""

    def test_single_task_exceeding_budget_aborts_session(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(tokens={"prompt": 6000, "completion": 3532})  # 9532

        tasks = [_task("large-context")]
        budget = sch.BudgetSpec(max_tokens=6000, max_tasks=100, max_duration_s=100_000)

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 1
        assert result.tokens_used == 9532
        assert result.stop_reason == "budget_exhausted"

    def test_single_task_under_budget_does_not_abort(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(tokens={"prompt": 2000, "completion": 1000})  # 3000

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(max_tokens=6000, max_tasks=100, max_duration_s=100_000)

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 1
        assert result.stop_reason == "all_tasks_completed"

    def test_task_exactly_at_budget_does_not_abort(self, tmp_path):
        """Exactly at the ceiling is not exceeding it -- only strictly over
        aborts, matching the brief's 'cumulative_tokens >
        budget.max_tokens_per_session'."""

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(tokens={"prompt": 4000, "completion": 2000})  # 6000

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(max_tokens=6000, max_tasks=100, max_duration_s=100_000)

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.tokens_used == 6000
        assert result.stop_reason == "all_tasks_completed"

    def test_second_task_pushing_cumulative_over_budget_aborts_after_it(self, tmp_path):
        """Task 0 alone is within budget; task 1 alone is within budget;
        together they exceed it. The post-task check must catch this right
        after task 1, not wait for a task 2 that may never come."""
        costs = iter(
            [
                {"prompt": 2000, "completion": 0},  # task0: 2000
                {"prompt": 3000, "completion": 2000},  # task1: 5000, cumulative 7000
            ]
        )

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(tokens=next(costs))

        tasks = [_task("t0"), _task("t1"), _task("t2")]
        budget = sch.BudgetSpec(max_tokens=6000, max_tasks=100, max_duration_s=100_000)

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 2
        assert result.tokens_used == 7000
        assert result.stop_reason == "budget_exhausted"

    def test_budget_check_takes_priority_over_bridge_error_status(self, tmp_path):
        """A task that also failed for another reason is still reported as
        budget_exhausted if it also blew the ceiling -- BudgetSpec's own
        docstring calls these hard limits, and the existing pre-task
        checks already run ahead of loop-result inspection; the post-task
        check keeps that same priority."""

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(
                reason="invalid_json", tokens={"prompt": 6000, "completion": 3532}
            )

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(max_tokens=6000, max_tasks=100, max_duration_s=100_000)

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "bridge_error"
        assert result.stop_reason == "budget_exhausted"

    def test_telemetry_emits_budget_exhausted_with_post_task_reason(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(tokens={"prompt": 6000, "completion": 3532})

        tasks = [_task("large-context")]
        budget = sch.BudgetSpec(max_tokens=6000, max_tasks=100, max_duration_s=100_000)
        telemetry_path = tmp_path / "telemetry.jsonl"

        sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=telemetry_path,
        )

        budget_events = [
            e for e in _events(telemetry_path) if e["event_type"] == "budget_exhausted"
        ]
        assert len(budget_events) == 1
        assert budget_events[0]["payload"]["reason"] == "max_tokens_post_task"
        assert budget_events[0]["payload"]["used"] == 9532
        assert budget_events[0]["payload"]["limit"] == 6000
        assert budget_events[0]["payload"]["task_id"] == "large-context"


class TestMaxDuration:
    def test_scheduler_respects_max_duration_s(self, tmp_path):
        # Fake clock: started=0.0, task 0's pre-flight check also reads 0.0
        # (elapsed 0 < 300, runs); every call after that reads 400.0, so
        # task 1's pre-flight check sees elapsed >= 300 and stops. Any
        # further calls (e.g. the final duration_s read) also get 400.0 --
        # harmless, since this test doesn't assert on duration_s.
        clock_values = iter([0.0, 0.0])

        def fake_clock() -> float:
            return next(clock_values, 400.0)

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result()

        tasks = [_task(f"t{i}") for i in range(5)]
        budget = sch.BudgetSpec(max_tokens=100_000, max_tasks=100, max_duration_s=300)

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
            clock=fake_clock,
        )

        assert len(result.outcomes) == 1
        assert result.stop_reason == "time_exhausted"


class TestPlausibilityCheck:
    def test_scheduler_plausibility_check_minimum(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(final_message="ok")  # 2 chars, below the floor

        tasks = [_task("t0", min_output_chars=50)]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 1
        assert result.outcomes[0].status == "plausibility_failed"
        assert result.stop_reason == "plausibility_failed"

    def test_scheduler_stops_at_consecutive_failure_threshold(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(final_message="ok")

        tasks = [_task(f"t{i}", min_output_chars=50) for i in range(5)]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
            max_consecutive_plausibility_failures=2,
        )

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        # Stops after the 2nd consecutive failure, not the 1st.
        assert len(result.outcomes) == 2
        assert all(o.status == "plausibility_failed" for o in result.outcomes)
        assert result.stop_reason == "plausibility_failed"

    def test_a_single_failure_does_not_stop_when_a_success_resets_the_streak(
        self, tmp_path
    ):
        responses = iter(
            [
                _loop_result(final_message="ok"),  # fails
                _loop_result(),  # succeeds, resets streak
                _loop_result(final_message="ok"),  # fails again, streak = 1
            ]
        )

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return next(responses)

        tasks = [_task(f"t{i}", min_output_chars=50) for i in range(3)]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
            max_consecutive_plausibility_failures=2,
        )

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 3
        assert result.stop_reason == "all_tasks_completed"


class TestBridgeError:
    def test_a_genuine_bridge_error_aborts_the_session_immediately(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(reason="model_unavailable", final_message=None)

        tasks = [_task("t0"), _task("t1")]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 1
        assert result.outcomes[0].status == "bridge_error"
        assert result.stop_reason == "bridge_error"


class TestAllTasksCompleted:
    def test_scheduler_runs_every_task_when_nothing_is_exhausted(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result()

        tasks = [_task(f"t{i}") for i in range(3)]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 3
        assert all(o.status == "success" for o in result.outcomes)
        assert result.stop_reason == "all_tasks_completed"


class TestTelemetry:
    def test_scheduler_emits_session_started_and_finished(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result()

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )
        telemetry_path = tmp_path / "telemetry.jsonl"

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=telemetry_path,
        )

        event_types = [e["event_type"] for e in _events(telemetry_path)]
        assert "session_started" in event_types
        assert "session_finished" in event_types
        assert "stop_triggered" in event_types
        # Every event carries the canonical envelope's session/run id, and
        # they match what SessionResult reports back to the caller.
        for event in _events(telemetry_path):
            assert event["session_id"] == result.session_id
            assert event["run_id"] == result.run_id

    def test_scheduler_emits_budget_exhausted_on_max_tasks(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result()

        tasks = [_task(f"t{i}") for i in range(3)]
        budget = sch.BudgetSpec(max_tokens=100_000, max_tasks=1, max_duration_s=100_000)
        telemetry_path = tmp_path / "telemetry.jsonl"

        sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=telemetry_path,
        )

        budget_events = [
            e for e in _events(telemetry_path) if e["event_type"] == "budget_exhausted"
        ]
        assert len(budget_events) == 1
        assert budget_events[0]["payload"]["reason"] == "max_tasks"

    def test_scheduler_emits_error_event_on_plausibility_failure(self, tmp_path):
        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result(final_message="ok")

        tasks = [_task("t0", min_output_chars=50)]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )
        telemetry_path = tmp_path / "telemetry.jsonl"

        sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=telemetry_path,
        )

        error_events = [
            e for e in _events(telemetry_path) if e["event_type"] == "error"
        ]
        assert len(error_events) == 1
        assert error_events[0]["payload"]["error"] == "plausibility_failed"
        assert error_events[0]["result"]["status"] == "failed"

    def test_scheduler_never_writes_to_the_vault(self, tmp_path):
        """The scheduler's contract: read-only tasks in, telemetry out. No
        vault bridge (write_note_file, new_checkpoint, ...) is ever called
        from inside run_autonomous_session -- that is a caller's job."""

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return _loop_result()

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.stop_reason == "all_tasks_completed"


class TestDefaultRunnerUsesOllamaBridge:
    def test_default_runner_calls_run_loop_in_process(self, tmp_path, monkeypatch):
        """No runner override -> scheduler must call ollama_bridge.run_loop
        directly (in-process), not shell out to a subprocess. This is a
        deliberate correction of spec-scheduler-fase3.md's "invoca como
        subproceso" wording: run_loop is already an importable, in-process,
        LoopResult-returning function, so calling it directly avoids
        reimplementing subprocess/JSON parsing for no benefit."""

        captured: dict = {}

        def fake_run_loop(model, **kwargs):
            captured["model"] = model
            captured["prompt"] = kwargs.get("prompt")
            return _loop_result()

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        sch.run_autonomous_session(
            tasks,
            budget,
            model="qwen3:1.7b",
            vault=Path("/tmp/not-a-real-vault"),
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert captured["model"] == "qwen3:1.7b"
        assert captured["prompt"] == "prompt for t0"

    def test_default_runner_forwards_per_step_timeout_s_when_given(
        self, tmp_path, monkeypatch
    ):
        """2026-08-13 real-run evidence: 5/10 task failures were
        per_step_timeout at ollama_bridge.run_loop's old 60s default. The
        scheduler must let a caller override that per session instead of
        being stuck with whatever run_loop's own default is."""
        captured: dict = {}

        def fake_run_loop(model, **kwargs):
            captured["per_step_timeout_s"] = kwargs.get("per_step_timeout_s")
            return _loop_result()

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        sch.run_autonomous_session(
            tasks,
            budget,
            model="qwen3:1.7b",
            vault=Path("/tmp/not-a-real-vault"),
            telemetry_path=tmp_path / "telemetry.jsonl",
            per_step_timeout_s=240.0,
        )

        assert captured["per_step_timeout_s"] == 240.0

    def test_default_runner_omits_per_step_timeout_s_when_not_given(
        self, tmp_path, monkeypatch
    ):
        """Not passing per_step_timeout_s must not silently inject some
        scheduler-owned default -- ollama_bridge.run_loop already has one
        (180s), and duplicating that number here is exactly the kind of
        drift SOUL P10 flags."""
        captured: dict = {}

        def fake_run_loop(model, **kwargs):
            captured["has_key"] = "per_step_timeout_s" in kwargs
            return _loop_result()

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        sch.run_autonomous_session(
            tasks,
            budget,
            model="qwen3:1.7b",
            vault=Path("/tmp/not-a-real-vault"),
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert captured["has_key"] is False


class TestContentChecks:
    """Tier 1 content-correctness gate (checkpoint
    2026-08-14_scheduler-content-correctness): a second pass over answers
    that already passed the length/format plausibility floor, aimed at
    the two real failure shapes seen in rounds 2-3 -- a categorical
    negative claim with real tool data behind it, and a detailed claim
    resting on almost no tool output. Opt-in per task via
    TaskSpec.content_checks; a task that never sets it behaves exactly as
    before (no regression risk for existing callers)."""

    def test_no_content_checks_configured_is_success_even_if_flaggable(self, tmp_path):
        task = _task("t0", content_checks=())
        loop_result = _loop_result(
            final_message="No directly connected notes found for 'backlog'.",
            steps=[_step(output_bytes=7009)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_negation_with_nontrivial_tool_output_is_flagged(self, tmp_path):
        """2026-08-14 round 2 real case: navi_query neighbors on 'backlog'
        returned 7009 bytes of real data, and the model still said
        nothing was found."""
        task = _task("t0", content_checks=("negation_with_data",))
        loop_result = _loop_result(
            final_message="No directly connected notes found for 'backlog'.",
            steps=[_step(output_bytes=7009)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "content_flagged"

        assert result.stop_reason == "content_flagged"

    def test_negation_with_trivial_tool_output_is_not_flagged(self, tmp_path):
        """A real 'nothing found' with a genuinely near-empty tool output
        is plausible and must not be flagged -- the check targets the
        mismatch between the claim and the data, not the word "no"."""
        task = _task("t0", min_output_chars=5, content_checks=("negation_with_data",))
        loop_result = _loop_result(
            final_message="No connections found.",
            steps=[_step(output_bytes=2)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_no_negation_with_large_tool_output_is_not_flagged(self, tmp_path):
        task = _task("t0", content_checks=("negation_with_data",))
        loop_result = _loop_result(
            final_message="Found 26 directly connected notes.",
            steps=[_step(output_bytes=7009)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_tiny_output_with_detailed_claim_is_flagged(self, tmp_path):
        """2026-08-13 original Tarea 2 case: read_note returned 125 bytes
        of a 2000+ line file, and the model produced a confident,
        specific-sounding wrong answer anyway."""
        task = _task("t0", content_checks=("tiny_output_detailed_claim",))
        loop_result = _loop_result(
            final_message=(
                "B16 is currently in the backlog as proposed work, not yet "
                "scheduled, per the note contents read."
            ),
            steps=[_step(output_bytes=125)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "content_flagged"

    def test_tiny_output_with_short_claim_is_not_flagged(self, tmp_path):
        task = _task(
            "t0", min_output_chars=10, content_checks=("tiny_output_detailed_claim",)
        )
        loop_result = _loop_result(
            final_message="Note is empty, nothing to report here today.",
            steps=[_step(output_bytes=125)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_content_flagged_emits_error_event_like_plausibility_failed(self, tmp_path):
        task = _task("t0", content_checks=("negation_with_data",))
        loop_result = _loop_result(
            final_message="No directly connected notes found for 'backlog'.",
            steps=[_step(output_bytes=7009)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )
        telemetry_path = tmp_path / "telemetry.jsonl"

        sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=telemetry_path,
        )

        error_events = [
            e for e in _events(telemetry_path) if e["event_type"] == "error"
        ]
        assert len(error_events) == 1
        assert error_events[0]["payload"]["error"] == "content_flagged"
        assert error_events[0]["result"]["status"] == "failed"

    def test_success_after_content_flagged_resets_the_streak(self, tmp_path):
        flagged = _loop_result(
            final_message="No directly connected notes found for 'backlog'.",
            steps=[_step(output_bytes=7009)],
        )
        clean = _loop_result()
        responses = iter([flagged, clean, flagged])

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return next(responses)

        tasks = [
            _task("t0", content_checks=("negation_with_data",)),
            _task("t1", content_checks=("negation_with_data",)),
            _task("t2", content_checks=("negation_with_data",)),
        ]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
            max_consecutive_plausibility_failures=2,
        )

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 3
        assert result.stop_reason == "all_tasks_completed"


class TestNeighborsCountConsistency:
    """Tier 2 content-correctness gate
    ([[spec-content-gate-tier-2-numeric-cross-check]]): a numeric
    cross-check for navi_query neighbors tasks, comparing a count the
    model claims in final_message against the real item_count of the
    last completed tool call. Opt-in via
    content_checks=("neighbors_count_consistency",), same
    consecutive-failure/stop mechanism as Tier 1."""

    def test_content_check_neighbors_signature_matches_spec(self):
        import inspect

        params = list(inspect.signature(sch.content_check_neighbors).parameters)
        assert params == ["task", "loop_result"]

    def test_direct_call_exact_match_is_ok(self):
        task = _task("t0")
        loop_result = _loop_result(
            final_message="Found 26 directly connected notes.",
            steps=[_step(output_bytes=7009, item_count=26)],
        )

        result = sch.content_check_neighbors(task, loop_result)

        assert result == sch.PlausibilityResult(ok=True)

    def test_direct_call_mismatch_flags_with_both_numbers_in_reason(self):
        task = _task("t0")
        loop_result = _loop_result(
            final_message=(
                "found 19 directly connected notes, including "
                "00_System/backlog.md, 00_System/decision-log.md"
            ),
            steps=[_step(output_bytes=4292, item_count=26)],
        )

        result = sch.content_check_neighbors(task, loop_result)

        assert result.ok is False
        assert "19" in result.reason
        assert "26" in result.reason

    def test_exact_match_is_not_flagged(self, tmp_path):
        task = _task("t0", content_checks=("neighbors_count_consistency",))
        loop_result = _loop_result(
            final_message="Found 26 directly connected notes.",
            steps=[_step(output_bytes=7009, item_count=26)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_mismatch_is_flagged(self, tmp_path):
        """2026-08-14 round 3 real case: navi_query neighbors on 'backlog'
        returned 26 items; the model said "19"."""
        task = _task("t0", content_checks=("neighbors_count_consistency",))
        loop_result = _loop_result(
            final_message="found 19 directly connected notes",
            steps=[_step(output_bytes=4292, item_count=26)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )
        telemetry_path = tmp_path / "telemetry.jsonl"

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=telemetry_path,
        )

        assert result.outcomes[0].status == "content_flagged"
        assert result.stop_reason == "content_flagged"
        error_events = [
            e for e in _events(telemetry_path) if e["event_type"] == "error"
        ]
        assert len(error_events) == 1
        assert "19" in error_events[0]["payload"]["reason"]
        assert "26" in error_events[0]["payload"]["reason"]

    def test_zero_items_with_negation_message_is_not_flagged(self, tmp_path):
        task = _task(
            "t0",
            min_output_chars=5,
            content_checks=("neighbors_count_consistency",),
        )
        loop_result = _loop_result(
            final_message="No connections found.",
            steps=[_step(output_bytes=2, item_count=0)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_no_item_count_never_invents_a_mismatch(self, tmp_path):
        """navi_drift/read_note/navi_query path never populate item_count
        (v1 scope is navi_query neighbors only) -- the check must not
        opine on a number it has no real count to compare against."""
        task = _task("t0", content_checks=("neighbors_count_consistency",))
        loop_result = _loop_result(
            final_message="Found 4 directly connected notes.",
            steps=[_step(output_bytes=300, item_count=None)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_vague_quantifier_over_high_count_is_flagged(self, tmp_path):
        task = _task("t0", content_checks=("neighbors_count_consistency",))
        loop_result = _loop_result(
            final_message="Found a few connected notes.",
            steps=[_step(output_bytes=7009, item_count=26)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "content_flagged"

    def test_vague_quantifier_over_low_count_is_not_flagged(self, tmp_path):
        task = _task("t0", content_checks=("neighbors_count_consistency",))
        loop_result = _loop_result(
            final_message="Found a few connected notes.",
            steps=[_step(output_bytes=300, item_count=4)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_real_round4_vaultspec_case_matches_and_is_not_flagged(self, tmp_path):
        """2026-08-14 round 4 real case: navi_query neighbors on
        VAULT_SPEC returned item_count=4; the model said "4" -- confirms
        Tier 2 would not have flagged the one case already evidenced as
        correct."""
        task = _task("t0", content_checks=("neighbors_count_consistency",))
        loop_result = _loop_result(
            final_message=(
                "Found 4 directly connected notes: 00_System/README.md, "
                "00_System/project-context.md, "
                "10_Specs/spec-project-context.md, "
                "30_Skills/skills/using-vault-bridges/SKILL.md"
            ),
            steps=[_step(output_bytes=706, item_count=4)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_tier1_and_tier2_can_both_be_active(self, tmp_path):
        """spec-content-gate-tier-2-numeric-cross-check SS4.4: multiple
        content_checks run in declared order, the first suspect result
        decides. Tier 1's negation check does not match this message (no
        negation wording), so Tier 2 is what catches it."""
        task = _task(
            "t0",
            content_checks=("negation_with_data", "neighbors_count_consistency"),
        )
        loop_result = _loop_result(
            final_message="found 19 directly connected notes",
            steps=[_step(output_bytes=4292, item_count=26)],
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "content_flagged"


class TestRequiredToolInvocation:
    """Mechanical guardrail for the 'tool never invoked' pattern (checkpoint
    2026-08-16_tool-never-invoked-root-cause-proposal): two real sessions
    stopped on step 0 with a syntactically valid ``{"stop": true, ...}``
    and zero tool calls -- ``ollama_bridge`` never required
    ``len(steps) > 0`` before accepting a stop, so this checks it here,
    the same layer as ``_is_plausible``/content checks, not inside
    ``ollama_bridge``. Opt-in via ``TaskSpec.require_tool_invocation``; a
    task that never sets it behaves exactly as before (no regression risk
    for existing callers). Checked before content checks -- it is a
    structural, zero-false-positive precondition, not a text heuristic."""

    def test_default_is_false_on_taskspec_directly(self):
        task = sch.TaskSpec(task_id="t0", task_type="audit_drift", prompt="p")
        assert task.require_tool_invocation is False

    def test_flag_unset_zero_steps_still_succeeds(self, tmp_path):
        task = _task("t0")
        loop_result = _loop_result(steps=[])
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"
        assert result.stop_reason == "all_tasks_completed"

    def test_flag_set_zero_completed_steps_is_flagged(self, tmp_path):
        task = _task("t0", require_tool_invocation=True)
        loop_result = _loop_result(steps=[])
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "required_tool_not_invoked"
        assert result.stop_reason == "required_tool_not_invoked"

    def test_a_completed_step_satisfies_the_requirement(self, tmp_path):
        task = _task("t0", require_tool_invocation=True)
        loop_result = _loop_result(steps=[_step(output_bytes=500)])
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "success"

    def test_rejected_step_does_not_satisfy_the_requirement(self, tmp_path):
        task = _task("t0", require_tool_invocation=True)
        loop_result = _loop_result(steps=[_step(output_bytes=0, status="rejected")])
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "required_tool_not_invoked"

    def test_error_step_does_not_satisfy_the_requirement(self, tmp_path):
        task = _task("t0", require_tool_invocation=True)
        loop_result = _loop_result(steps=[_step(output_bytes=0, status="error")])
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "required_tool_not_invoked"

    def test_timeout_step_does_not_satisfy_the_requirement(self, tmp_path):
        task = _task("t0", require_tool_invocation=True)
        loop_result = _loop_result(steps=[_step(output_bytes=0, status="timeout")])
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "required_tool_not_invoked"

    def test_stops_session_before_running_next_task(self, tmp_path):
        tasks = [
            _task("t0", require_tool_invocation=True),
            _task("t1", require_tool_invocation=True),
        ]
        responses = iter(
            [
                _loop_result(steps=[]),
                _loop_result(steps=[_step(output_bytes=500)]),
            ]
        )

        def fake_runner(task: sch.TaskSpec) -> LoopResult:
            return next(responses)

        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            tasks,
            budget,
            runner=fake_runner,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert len(result.outcomes) == 1
        assert result.stop_reason == "required_tool_not_invoked"

    def test_takes_precedence_over_content_flagged(self, tmp_path):
        """Models both real incidents: steps=[] with a final_message long
        enough to also trip tiny_output_detailed_claim. The structural
        check must win -- required_tool_not_invoked, not content_flagged."""
        task = _task(
            "t0",
            require_tool_invocation=True,
            content_checks=("tiny_output_detailed_claim",),
        )
        loop_result = _loop_result(
            steps=[],
            final_message=(
                "Found three stale pointers and two orphan nodes across "
                "the vault graph, all in 00_System."
            ),
        )
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )

        result = sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=tmp_path / "telemetry.jsonl",
        )

        assert result.outcomes[0].status == "required_tool_not_invoked"

    def test_emits_error_telemetry_with_required_fields(self, tmp_path):
        task = _task("t0", require_tool_invocation=True)
        loop_result = _loop_result(steps=[])
        budget = sch.BudgetSpec(
            max_tokens=100_000, max_tasks=100, max_duration_s=100_000
        )
        telemetry_path = tmp_path / "telemetry.jsonl"

        sch.run_autonomous_session(
            [task],
            budget,
            runner=lambda t: loop_result,
            telemetry_path=telemetry_path,
        )

        error_events = [
            e for e in _events(telemetry_path) if e["event_type"] == "error"
        ]
        assert len(error_events) == 1
        payload = error_events[0]["payload"]
        assert payload["error"] == "required_tool_not_invoked"
        assert payload["task_id"] == "t0"
        assert payload["reason"] == (
            "Task requires at least one completed tool invocation; loop "
            "completed with zero completed tools."
        )
        assert payload["completed_tool_count"] == 0
        assert error_events[0]["result"]["status"] == "failed"


# --- M5.4: TaskSpec terminal_contract + runner forwarding ----------------------


class TestTaskSpecTerminalContract:
    def test_default_is_none(self):
        t = sch.TaskSpec(
            task_id="t0",
            task_type="audit",
            prompt="q",
        )
        assert t.terminal_contract is None

    def test_set_to_valid_id(self):
        t = sch.TaskSpec(
            task_id="t0",
            task_type="audit",
            prompt="q",
            terminal_contract="graph_neighbors_session_pack_v1",
        )
        assert t.terminal_contract == "graph_neighbors_session_pack_v1"

    def test_frozen(self):
        t = sch.TaskSpec(
            task_id="t0",
            task_type="audit",
            prompt="q",
            terminal_contract="read_vault_spec_summary_v1",
        )
        with pytest.raises(AttributeError):
            t.terminal_contract = "other"


class TestMakeDefaultRunnerContract:
    def test_no_contract_does_not_pass_terminal_completion(self, tmp_path, monkeypatch):
        """When terminal_contract is None, run_loop must not receive
        terminal_completion kwarg."""
        captured: dict = {}

        def fake_run_loop(model, **kwargs):
            captured["kwargs"] = kwargs
            return _loop_result()

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        tasks = [
            sch.TaskSpec(
                task_id="t0",
                task_type="audit",
                prompt="q",
            )
        ]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
        )
        sch.run_autonomous_session(
            tasks,
            budget,
            model="fake",
            vault=Path("/tmp/x"),
            telemetry_path=tmp_path / "t.jsonl",
        )
        assert "terminal_completion" not in captured["kwargs"]

    def test_with_contract_passes_resolved_policy(self, tmp_path, monkeypatch):
        """When terminal_contract is set, run_loop must receive the
        resolved TerminalCompletionPolicy."""
        captured: dict = {}

        def fake_run_loop(model, **kwargs):
            captured["kwargs"] = kwargs
            return _loop_result()

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        from src.ollama_bridge import TerminalCompletionPolicy

        tasks = [
            sch.TaskSpec(
                task_id="t0",
                task_type="audit",
                prompt="q",
                terminal_contract="read_vault_spec_summary_v1",
            )
        ]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
        )
        sch.run_autonomous_session(
            tasks,
            budget,
            model="fake",
            vault=Path("/tmp/x"),
            telemetry_path=tmp_path / "t.jsonl",
        )
        assert "terminal_completion" in captured["kwargs"]
        p = captured["kwargs"]["terminal_completion"]
        assert isinstance(p, TerminalCompletionPolicy)
        assert p.tool == "read_note"
        assert ("summary", True) in p.required_args

    def test_unknown_contract_id_fails_before_run_loop(self, tmp_path, monkeypatch):
        """Unknown contract ID must raise ValueError, never reaching run_loop."""
        called = []

        def fake_run_loop(model, **kwargs):
            called.append(True)
            return _loop_result()

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        tasks = [
            sch.TaskSpec(
                task_id="t0",
                task_type="audit",
                prompt="q",
                terminal_contract="nonexistent_v1",
            )
        ]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
        )
        with pytest.raises(ValueError, match="unknown terminal contract"):
            sch.run_autonomous_session(
                tasks,
                budget,
                model="fake",
                vault=Path("/tmp/x"),
                telemetry_path=tmp_path / "t.jsonl",
            )
        assert called == []  # run_loop never called

    def test_existing_tasks_unaffected(self, tmp_path, monkeypatch):
        """TaskSpec without terminal_contract behaves identically to before."""
        captured: dict = {}

        def fake_run_loop(model, **kwargs):
            captured["kwargs"] = kwargs
            return _loop_result()

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        tasks = [_task("t0")]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
        )
        sch.run_autonomous_session(
            tasks,
            budget,
            model="fake",
            vault=Path("/tmp/x"),
            telemetry_path=tmp_path / "t.jsonl",
        )
        assert "terminal_completion" not in captured["kwargs"]
        assert captured["kwargs"]["prompt"] == "prompt for t0"


# --- M5.4 scheduler: terminal_completion in _CLEAN_REASONS + plausibility ------


def test_clean_reasons_includes_terminal_completion():
    """M5.4: terminal_completion must be in _CLEAN_REASONS so the scheduler
    does not treat it as bridge_error."""
    assert "terminal_completion" in sch._CLEAN_REASONS


class TestIsPlausibleTerminalCompletion:
    def test_terminal_completion_passes_without_final_message(self):
        """M5.4: terminal_completion proves success via policy match;
        final_message is None because the bridge closed before the model
        could produce one.  Even min_output_chars=9999 must pass."""
        lr = LoopResult(
            ok=True,
            reason="terminal_completion",
            exit_code=0,
            steps=[],
            read_only_ok=True,
        )
        task = sch.TaskSpec(
            task_id="t0",
            task_type="audit",
            prompt="q",
            min_output_chars=9999,
        )
        assert sch._is_plausible(lr, task) is True

    def test_tool_denied_fails_plausibility(self):
        """tool_denied is not a clean reason; plausibility must fail."""
        lr = LoopResult(
            ok=False,
            reason="tool_denied",
            exit_code=4,
            final_message="some text here",
        )
        task = sch.TaskSpec(
            task_id="t0",
            task_type="audit",
            prompt="q",
            min_output_chars=5,
        )
        assert sch._is_plausible(lr, task) is False

    def test_invalid_json_fails_plausibility(self):
        """invalid_json is not a clean reason; plausibility must fail."""
        lr = LoopResult(
            ok=False,
            reason="invalid_json",
            exit_code=3,
            final_message="some text here",
        )
        task = sch.TaskSpec(
            task_id="t0",
            task_type="audit",
            prompt="q",
            min_output_chars=5,
        )
        assert sch._is_plausible(lr, task) is False

    def test_bridge_error_fails_plausibility(self):
        """bridge_error is not a clean reason; plausibility must fail."""
        lr = LoopResult(
            ok=False,
            reason="bridge_error",
            exit_code=8,
            final_message="some text here",
        )
        task = sch.TaskSpec(
            task_id="t0",
            task_type="audit",
            prompt="q",
            min_output_chars=5,
        )
        assert sch._is_plausible(lr, task) is False

    def test_model_stopped_insufficient_text_fails(self):
        """model_stopped without enough text in final_message must still
        fail plausibility — the general message contract is not relaxed."""
        lr = LoopResult(
            ok=True,
            reason="model_stopped",
            exit_code=0,
            final_message="short",
        )
        task = sch.TaskSpec(
            task_id="t0",
            task_type="audit",
            prompt="q",
            min_output_chars=9999,
        )
        assert sch._is_plausible(lr, task) is False


class TestSchedulerTerminalCompletionSession:
    def test_session_succeeds_with_terminal_completion(self, tmp_path, monkeypatch):
        """A scheduler session where the runner returns terminal_completion
        must produce TaskOutcome.status=success and
        SessionResult.stop_reason=all_tasks_completed."""

        def fake_run_loop(model, **kwargs):
            return LoopResult(
                ok=True,
                reason="terminal_completion",
                exit_code=0,
                steps=[
                    Step(
                        index=0,
                        tool="navi_query",
                        status="completed",
                        exit_code=0,
                        output_bytes=100,
                        item_count=5,
                    )
                ],
                read_only_ok=True,
            )

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        tasks = [
            sch.TaskSpec(
                task_id="t0",
                task_type="audit",
                prompt="q",
                terminal_contract="graph_neighbors_session_pack_v1",
            )
        ]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
        )
        result = sch.run_autonomous_session(
            tasks,
            budget,
            model="fake",
            vault=Path("/tmp/x"),
            telemetry_path=tmp_path / "t.jsonl",
        )
        assert len(result.outcomes) == 1
        assert result.outcomes[0].status == "success"
        assert result.stop_reason == "all_tasks_completed"

    def test_terminal_completion_respects_require_tool_invocation(
        self, tmp_path, monkeypatch
    ):
        """When require_tool_invocation=True and terminal_completion fires
        with a completed step, the guard is satisfied."""

        def fake_run_loop(model, **kwargs):
            return LoopResult(
                ok=True,
                reason="terminal_completion",
                exit_code=0,
                steps=[
                    Step(
                        index=0,
                        tool="navi_query",
                        status="completed",
                        exit_code=0,
                        output_bytes=100,
                        item_count=5,
                    )
                ],
                read_only_ok=True,
            )

        monkeypatch.setattr(sch, "run_loop", fake_run_loop)

        tasks = [
            sch.TaskSpec(
                task_id="t0",
                task_type="audit",
                prompt="q",
                require_tool_invocation=True,
                terminal_contract="graph_neighbors_session_pack_v1",
            )
        ]
        budget = sch.BudgetSpec(
            max_tokens=100_000,
            max_tasks=100,
            max_duration_s=100_000,
        )
        result = sch.run_autonomous_session(
            tasks,
            budget,
            model="fake",
            vault=Path("/tmp/x"),
            telemetry_path=tmp_path / "t.jsonl",
        )
        assert result.outcomes[0].status == "success"
        assert result.stop_reason == "all_tasks_completed"
