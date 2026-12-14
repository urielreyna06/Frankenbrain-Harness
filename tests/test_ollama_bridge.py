"""Tests for src/ollama_bridge.py (Ollama -> read-only bridge loop).

Contract locked here (design 2026-08-11, section 9):

- The whitelist is mechanical and deny-by-default: only ``navi_query`` /
  ``read_note`` / ``navi_drift`` may run; anything else is ``tool_denied``
  before any subprocess is spawned.
- Args are validated before execution: a required key missing, an unknown
  key, or a forbidden key (``out``, ``graph``, ``vault``, ``telemetry``, ...
  or anything starting with ``-``) is ``invalid_args`` -- the bridge only
  passes flags it injected itself.
- The loop is bounded by ``max_steps`` and a per-step timeout; the model
  output is parsed strictly and no tool runs until the JSON is valid.
- Exit codes: 0 ``model_stopped``, 1 ``max_steps``, 2 ``model_unavailable``,
  3 ``invalid_json``, 4 ``tool_denied``, 5 ``invalid_args``,
  6 ``per_step_timeout``, 7 ``telemetry_error``, 8 ``bridge_error``.
- The bridge never writes the vault: graph.json bytes and the vault HEAD must
  be identical before and after a run (``read_only_ok``).
- Telemetry is opt-in via ``--telemetry-path`` / ``FB_TELEMETRY_PATH``; the
  vault telemetry file is never written by default. Events carry the canonical
  U4 envelope and content only as ``content_sha256``.

The LLM is faked by monkeypatching ``call_model``; the bridge subprocesses
against real ``src.navi_query`` / ``src.read_note`` / ``src.navi_drift``
against a ``tmp_path`` vault, so the read-only guarantee is exercised through
the real CLI.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from src import ollama_bridge
from src.contracts import BoundedWritePolicy, validate_bounded_write_policy
from src.telemetry import content_sha256
from src._vault import load_notes
from src.navi_query import main as navi_query_main
from src.telemetry import parse_events
from src.vault_graph import build_graph

_REAL_CALL_MODEL = ollama_bridge.call_model


def _write(vault: Path, rel: str, content: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _vault_and_graph(tmp_path: Path) -> tuple[Path, Path]:
    """Build a vault with the BASIC notes and index it with the real N1."""
    vault = tmp_path / "vault"
    _write(
        vault,
        "00_System/a.md",
        "---\ntitle: A\ntype: system\ntags: [x]\n---\n\nSee [[b]]\n",
    )
    _write(
        vault,
        "00_System/b.md",
        "---\ntitle: B\ntype: system\ntags: [y]\n---\n\nSee [[c]]\n",
    )
    _write(
        vault,
        "00_System/c.md",
        "---\ntitle: C\ntype: system\ntags: [z]\n---\n\nBody.\n",
    )
    data = build_graph(load_notes(vault))
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(
        json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return vault, graph_path


def _fake_llm(responses):
    """Return a call_model stand-in yielding scripted responses in order.

    call_model's contract is ``(text, tokens)``; these fakes report no
    token stats (``None``) unless a test cares about token aggregation.
    """
    queue = list(responses)

    def fake(model, conversation, *, timeout_s=None):
        assert queue, "call_model called more times than scripted responses"
        return queue.pop(0), None

    return fake


def _graph_sha(graph: Path) -> str | None:
    if not graph.is_file():
        return None
    import hashlib

    return hashlib.sha256(graph.read_bytes()).hexdigest()


@pytest.fixture
def vault_graph(tmp_path: Path) -> tuple[Path, Path]:
    return _vault_and_graph(tmp_path)


def _run(tmp_path, responses, *, max_steps=5, **kwargs):
    """Run the loop against the tmp vault/graph with the fake LLM."""
    vault, graph = _vault_and_graph(tmp_path)
    ollama_bridge.model_available = lambda model: None
    ollama_bridge.call_model = _fake_llm(responses)
    return ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="answer",
        max_steps=max_steps,
        **kwargs,
    )


# --- clean stop -----------------------------------------------------------------


def test_model_stop_exits_zero(tmp_path):
    result = _run(tmp_path, ['{"stop": true, "reason": "done"}'])
    assert result.exit_code == 0
    assert result.reason == "model_stopped"
    assert result.ok is True
    assert result.steps == []


def test_loop_result_final_message_set_on_stop(tmp_path):
    result = _run(
        tmp_path,
        ['{"stop": true, "reason": "Graph is in sync, no drift found."}'],
    )
    assert result.final_message == "Graph is in sync, no drift found."


def test_loop_result_final_message_none_when_not_stopped(tmp_path):
    tool_call = json.dumps(
        {"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}
    )
    result = _run(tmp_path, [tool_call, tool_call, tool_call], max_steps=3)
    assert result.reason == "max_steps"
    assert result.final_message is None


def test_loop_result_to_dict_includes_final_message(tmp_path):
    result = _run(tmp_path, ['{"stop": true, "reason": "done"}'])
    assert result.to_dict()["final_message"] == "done"


# --- budget / limits ------------------------------------------------------------


def test_max_steps_budget(tmp_path):
    tool_call = json.dumps(
        {"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}
    )
    result = _run(tmp_path, [tool_call, tool_call, tool_call], max_steps=3)
    assert result.exit_code == 1
    assert result.reason == "max_steps"
    assert len(result.steps) == 3


def test_model_timeout(tmp_path, monkeypatch):
    def slow(model, conversation, *, timeout_s=None):
        raise ollama_bridge.ModelTimeoutError("per-step timeout")

    monkeypatch.setattr(ollama_bridge, "call_model", slow)
    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    vault, graph = _vault_and_graph(tmp_path)
    result = ollama_bridge.run_loop(
        model="fake", vault=vault, graph=graph, prompt="answer", per_step_timeout_s=1
    )
    assert result.exit_code == 6
    assert result.reason == "per_step_timeout"


def test_default_per_step_timeout_is_180s():
    """2026-08-13 real-run evidence (checkpoint scheduler-real-runs): 5/10
    bridge_error task failures on qwen3:1.7b were per_step_timeout at the
    old 60s default -- a trivial prompt already took ~90s end to end. 180s
    is the corrected default, not a magic number: SOUL P6 evidence-first."""
    import inspect

    default = (
        inspect.signature(ollama_bridge.run_loop)
        .parameters["per_step_timeout_s"]
        .default
    )
    assert default == 180.0


def test_cli_per_step_timeout_default_is_180s():
    parser = ollama_bridge._build_parser()
    args = parser.parse_args(["--model", "fake", "--prompt", "hi"])
    assert args.per_step_timeout == 180.0


# --- Tier 2 content gate: Step.item_count ----------------------------------------


def test_step_item_count_defaults_to_none():
    step = ollama_bridge.Step(index=0, tool="navi_drift", status="completed")
    assert step.item_count is None


def test_step_to_dict_includes_item_count():
    step = ollama_bridge.Step(
        index=0, tool="navi_query", status="completed", item_count=3
    )
    assert step.to_dict()["item_count"] == 3


def test_navi_query_neighbors_populates_item_count(tmp_path):
    """spec-content-gate-tier-2-numeric-cross-check SS4.2: navi_query
    neighbors returns a top-level JSON list, so its length is the real
    item_count. Fixture vault is a chain a -> b -> c, so neighbors('a')
    is exactly [b]."""
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
    )
    assert result.exit_code == 0
    step = result.steps[0]
    assert step.tool == "navi_query"
    assert step.item_count == 1
    assert step.to_dict()["item_count"] == 1


def test_navi_query_path_item_count_is_none(tmp_path):
    """path returns a top-level dict, not a list -- the extractor must not
    guess at a count for a shape it was not built to handle."""
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "path", "source": "a", "target": "c"}}',
            '{"stop": true, "reason": "done"}',
        ],
    )
    assert result.exit_code == 0
    assert result.steps[0].item_count is None


def test_read_note_item_count_is_none(tmp_path):
    """item_count is scoped to navi_query only in v1 -- other tools never
    populate it, even on a successful completed step."""
    result = _run(
        tmp_path,
        [
            '{"tool": "read_note", "args": {"path": "00_System/a.md", "summary": true}}',
            '{"stop": true, "reason": "done"}',
        ],
    )
    assert result.exit_code == 0
    assert result.steps[0].tool == "read_note"
    assert result.steps[0].item_count is None


# --- model availability ---------------------------------------------------------


def test_model_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ollama_bridge, "model_available", lambda model: "ollama binary not found"
    )
    vault, graph = _vault_and_graph(tmp_path)
    result = ollama_bridge.run_loop(
        model="fake", vault=vault, graph=graph, prompt="answer"
    )
    assert result.exit_code == 2
    assert result.reason == "model_unavailable"
    assert result.steps == []


# --- output parsing -------------------------------------------------------------


def test_invalid_json(tmp_path):
    result = _run(tmp_path, ["this is not json"], max_invalid_json_retries=0)
    assert result.exit_code == 3
    assert result.reason == "invalid_json"


def test_non_object_json(tmp_path):
    result = _run(tmp_path, ["[1, 2, 3]"], max_invalid_json_retries=0)
    assert result.exit_code == 3
    assert result.reason == "invalid_json"


def test_missing_tool_key(tmp_path):
    result = _run(tmp_path, ['{"stop": false, "args": {}}'], max_invalid_json_retries=0)
    assert result.exit_code == 3
    assert result.reason == "invalid_json"


# --- retry-on-invalid-json (Ronda 7, spec-retry-on-invalid-json) ----------------


def test_max_invalid_json_retries_default_is_2():
    """Ronda 6 found 3/5 real sessions failing invalid_json despite a 600s
    budget -- the model answered on time with unparseable JSON. Ronda 7:
    retry the same prompt, since the identical prompt succeeded elsewhere
    in the same round (diag-cold-start-2)."""
    import inspect

    default = (
        inspect.signature(ollama_bridge.run_loop)
        .parameters["max_invalid_json_retries"]
        .default
    )
    assert default == 2


def test_cli_max_invalid_json_retries_default_is_2():
    parser = ollama_bridge._build_parser()
    args = parser.parse_args(["--model", "fake", "--prompt", "hi"])
    assert args.max_invalid_json_retries == 2


def test_retry_recovers_after_one_invalid_json(tmp_path):
    result = _run(
        tmp_path,
        [
            "this is not json",
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
        max_steps=3,
    )
    assert result.exit_code == 0
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1
    assert result.steps[0].tool == "navi_query"
    assert result.steps[0].invalid_json_retries == 1


def test_retry_recovers_after_two_invalid_json_at_default_budget(tmp_path):
    result = _run(
        tmp_path,
        [
            "this is not json",
            "still not json",
            '{"stop": true, "reason": "done"}',
        ],
        max_steps=1,
    )
    assert result.exit_code == 0
    assert result.reason == "model_stopped"


def test_retries_exhausted_falls_back_to_invalid_json(tmp_path):
    result = _run(
        tmp_path,
        ["this is not json", "still not json", "also not json"],
        max_steps=5,
    )
    assert result.exit_code == 3
    assert result.reason == "invalid_json"
    assert len(result.steps) == 1
    assert result.steps[0].status == "error"
    assert result.steps[0].error == "invalid_model_output"
    assert result.steps[0].invalid_json_retries == 2


def test_max_invalid_json_retries_zero_disables_retry(tmp_path):
    result = _run(
        tmp_path,
        ["this is not json"],
        max_invalid_json_retries=0,
    )
    assert result.exit_code == 3
    assert result.reason == "invalid_json"
    assert result.steps[0].invalid_json_retries == 0


def test_max_invalid_json_retries_one_gives_up_after_two_attempts(tmp_path):
    result = _run(
        tmp_path,
        ["this is not json", "still not json"],
        max_invalid_json_retries=1,
    )
    assert result.exit_code == 3
    assert result.steps[0].invalid_json_retries == 1


def test_step_invalid_json_retries_defaults_to_zero_on_success(tmp_path):
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
    )
    assert result.steps[0].invalid_json_retries == 0


def test_model_timeout_is_never_retried(tmp_path, monkeypatch):
    """Retries only apply to malformed JSON, per the brief -- a real
    per-step timeout means the model is slow/hung, and retrying that is a
    different (unrequested) mechanism than retrying a fast-but-malformed
    reply."""
    calls = []

    def slow(model, prompt, *, timeout_s=None):
        calls.append(prompt)
        raise ollama_bridge.ModelTimeoutError("per-step timeout")

    monkeypatch.setattr(ollama_bridge, "call_model", slow)
    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    vault, graph = _vault_and_graph(tmp_path)
    result = ollama_bridge.run_loop(
        model="fake", vault=vault, graph=graph, prompt="answer", per_step_timeout_s=1
    )
    assert result.exit_code == 6
    assert len(calls) == 1


def test_model_unavailable_is_never_retried(tmp_path, monkeypatch):
    calls = []

    def unavailable_call(model, prompt, *, timeout_s=None):
        calls.append(prompt)
        raise ollama_bridge.ModelUnavailableError("ollama run failed")

    monkeypatch.setattr(ollama_bridge, "call_model", unavailable_call)
    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    vault, graph = _vault_and_graph(tmp_path)
    result = ollama_bridge.run_loop(
        model="fake", vault=vault, graph=graph, prompt="answer"
    )
    assert result.exit_code == 2
    assert len(calls) == 1


def test_step_to_dict_includes_invalid_json_retries():
    step = ollama_bridge.Step(
        index=0, tool="navi_drift", status="completed", invalid_json_retries=1
    )
    assert step.to_dict()["invalid_json_retries"] == 1


def test_telemetry_model_request_carries_attempt_number(tmp_path):
    telemetry_path = tmp_path / "telemetry.jsonl"
    result = _run(
        tmp_path,
        ["this is not json", '{"stop": true, "reason": "done"}'],
        max_steps=1,
        telemetry_path=telemetry_path,
    )
    assert result.exit_code == 0
    events = parse_events(telemetry_path).events
    requests = [e for e in events if e["event_type"] == "model_request"]
    assert [e["payload"]["attempt"] for e in requests] == [1, 2]


def test_telemetry_emits_model_retry_event_on_invalid_json(tmp_path):
    telemetry_path = tmp_path / "telemetry.jsonl"
    _run(
        tmp_path,
        ["this is not json", '{"stop": true, "reason": "done"}'],
        max_steps=1,
        telemetry_path=telemetry_path,
    )
    events = parse_events(telemetry_path).events
    retries = [e for e in events if e["event_type"] == "model_retry"]
    assert len(retries) == 1
    assert retries[0]["payload"]["error"] == "invalid_model_output"
    assert retries[0]["payload"]["step"] == 0
    assert retries[0]["payload"]["attempt"] == 1
    assert retries[0]["result"]["status"] == "failed"


def test_telemetry_no_model_retry_event_when_first_attempt_valid(tmp_path):
    telemetry_path = tmp_path / "telemetry.jsonl"
    _run(
        tmp_path,
        ['{"stop": true, "reason": "done"}'],
        max_steps=1,
        telemetry_path=telemetry_path,
    )
    events = parse_events(telemetry_path).events
    assert [e for e in events if e["event_type"] == "model_retry"] == []


def test_telemetry_error_event_carries_invalid_json_retries_on_exhaustion(tmp_path):
    telemetry_path = tmp_path / "telemetry.jsonl"
    _run(
        tmp_path,
        ["this is not json", "still not json", "also not json"],
        max_steps=5,
        telemetry_path=telemetry_path,
    )
    events = parse_events(telemetry_path).events
    errors = [
        e
        for e in events
        if e["event_type"] == "error"
        and e["payload"].get("error") == "invalid_model_output"
    ]
    assert len(errors) == 1
    assert errors[0]["payload"]["invalid_json_retries"] == 2


# --- token accounting across retries (Ronda 8) ----------------------------------


def test_tokens_accumulate_across_retries_on_success(tmp_path, monkeypatch):
    """Ronda 7 found LoopResult.tokens only reflected the winning attempt --
    a session with 2 retries reported 3469 tokens when telemetry showed
    4860 really spent (the two failed attempts' 1391 tokens vanished).
    Fix: every attempt's tokens count, not only the one that parsed."""
    vault, graph = _vault_and_graph(tmp_path)
    scripted = [
        ("this is not json", {"prompt": 100, "completion": 50}),
        ("still not json", {"prompt": 100, "completion": 40}),
        ('{"stop": true, "reason": "done"}', {"prompt": 100, "completion": 30}),
    ]

    def fake(model, prompt, *, timeout_s=None):
        return scripted.pop(0)

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", fake)
    result = ollama_bridge.run_loop(
        model="fake-model", vault=vault, graph=graph, prompt="answer", max_steps=1
    )
    assert result.exit_code == 0
    assert result.tokens == {"prompt": 300, "completion": 120}


def test_tokens_accumulate_across_retries_on_exhaustion(tmp_path, monkeypatch):
    """The exhausted-retries case is the one Ronda 7 found reporting 0 --
    every attempt still spent real tokens even though none ever parsed."""
    vault, graph = _vault_and_graph(tmp_path)
    scripted = [
        ("this is not json", {"prompt": 100, "completion": 50}),
        ("still not json", {"prompt": 100, "completion": 40}),
        ("also not json", {"prompt": 100, "completion": 30}),
    ]

    def fake(model, prompt, *, timeout_s=None):
        return scripted.pop(0)

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", fake)
    result = ollama_bridge.run_loop(
        model="fake-model", vault=vault, graph=graph, prompt="answer", max_steps=5
    )
    assert result.exit_code == 3
    assert result.reason == "invalid_json"
    assert result.tokens == {"prompt": 300, "completion": 120}


def test_tokens_accumulate_across_retries_then_across_steps(tmp_path, monkeypatch):
    """The fix must not break the existing across-*steps* aggregation --
    step 0 retries once, step 1 succeeds first try; both contribute."""
    vault, graph = _vault_and_graph(tmp_path)
    scripted = [
        ("this is not json", {"prompt": 50, "completion": 10}),
        (
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            {"prompt": 50, "completion": 20},
        ),
        ('{"stop": true, "reason": "done"}', {"prompt": 60, "completion": 15}),
    ]

    def fake(model, prompt, *, timeout_s=None):
        return scripted.pop(0)

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", fake)
    result = ollama_bridge.run_loop(
        model="fake-model", vault=vault, graph=graph, prompt="answer", max_steps=3
    )
    assert result.exit_code == 0
    assert result.tokens == {"prompt": 160, "completion": 45}


def test_tokens_none_when_all_attempts_report_none(tmp_path):
    """A model transport that never reports token stats (call_model
    returning None) must still leave LoopResult.tokens as None, not
    accidentally synthesize a zeroed dict."""
    result = _run(
        tmp_path,
        ["this is not json", '{"stop": true, "reason": "done"}'],
        max_steps=1,
    )
    assert result.exit_code == 0
    assert result.tokens is None


def test_telemetry_error_event_includes_accumulated_tokens_on_exhaustion(tmp_path):
    telemetry_path = tmp_path / "telemetry.jsonl"
    result = _run(
        tmp_path,
        ["this is not json", "still not json", "also not json"],
        max_steps=5,
        telemetry_path=telemetry_path,
    )
    assert result.tokens is None  # the fake here reports no token stats
    events = parse_events(telemetry_path).events
    errors = [
        e
        for e in events
        if e["event_type"] == "error"
        and e["payload"].get("error") == "invalid_model_output"
    ]
    assert len(errors) == 1
    assert "tokens" in errors[0]["payload"]


# --- rendered prompt transport --------------------------------------------------


def _rendered_system_prompt() -> str:
    return ollama_bridge._SYSTEM_PROMPT.replace(
        "{tool_schemas}", ollama_bridge._tool_schemas_block()
    )


def test_render_prompt_includes_system_prompt():
    system = _rendered_system_prompt()
    conversation = [
        {"role": "system", "content": system},
        {"role": "user", "content": "hello"},
    ]
    rendered = ollama_bridge._render_prompt(conversation)
    assert "[SYSTEM]" in rendered
    assert system in rendered
    assert "[USER]" in rendered
    assert "hello" in rendered


def test_render_prompt_preserves_message_order():
    conversation = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "U1"},
        {"role": "assistant", "content": "A1"},
        {"role": "user", "content": "U2"},
    ]
    rendered = ollama_bridge._render_prompt(conversation)
    order = [
        rendered.index("[SYSTEM]"),
        rendered.index("U1"),
        rendered.index("A1"),
        rendered.index("U2"),
    ]
    assert order == sorted(order)
    assert order[0] < order[1] < order[2] < order[3]


def test_render_prompt_includes_assistant_history():
    conversation = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "Q"},
        {"role": "assistant", "content": '{"tool": "navi_query", "args": {}}'},
    ]
    rendered = ollama_bridge._render_prompt(conversation)
    assert "[ASSISTANT]" in rendered
    assert '{"tool": "navi_query", "args": {}}' in rendered


def test_render_prompt_marks_tool_feedback():
    conversation = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "Q"},
        {"role": "assistant", "content": '{"tool": "navi_query", "args": {}}'},
        {
            "role": "user",
            "content": "tool navi_query returned:\nstuff\n"
            "Reply with the next tool call or stop.",
        },
    ]
    rendered = ollama_bridge._render_prompt(conversation)
    assert "[TOOL_FEEDBACK]" in rendered
    assert "navi_query returned" in rendered
    assert rendered.count("[USER]") == 1


def test_each_step_receives_accumulated_context(tmp_path, monkeypatch):
    vault, graph = _vault_and_graph(tmp_path)
    received = []
    responses = [
        '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
        '{"stop": true, "reason": "done"}',
    ]

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return responses.pop(0), None

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", recording)
    result = ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="find neighbors",
        max_steps=3,
    )
    assert result.exit_code == 0
    assert len(received) == 2
    assert _rendered_system_prompt() in received[0]
    assert "[SYSTEM]" in received[0]
    assert "find neighbors" in received[0]
    assert '{"tool": "navi_query"' in received[1]
    assert "[ASSISTANT]" in received[1]
    assert "[TOOL_FEEDBACK]" in received[1]
    assert "navi_query returned" in received[1]


def test_call_model_argv_hidethinking_no_format(monkeypatch):
    captured = {}

    class FakeResult:
        returncode = 0
        stdout = '{"stop": true, "reason": "done"}'
        stderr = ""

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        return FakeResult()

    monkeypatch.setattr(ollama_bridge, "_ollama_binary", lambda: "ollama.exe")
    monkeypatch.setattr(ollama_bridge.subprocess, "run", fake_run)
    out, tokens = _REAL_CALL_MODEL("qwen3:1.7b", "some prompt", timeout_s=5)
    assert out == '{"stop": true, "reason": "done"}'
    assert tokens is None
    argv = captured["argv"]
    assert "--hidethinking" in argv
    assert "--verbose" in argv
    assert "--format" not in argv
    assert "--format json" not in argv
    assert "some prompt" == argv[-1]


def test_call_model_parses_real_token_stats_from_verbose_stderr(monkeypatch):
    class FakeResult:
        returncode = 0
        stdout = '{"stop": true, "reason": "done"}'
        stderr = (
            "total duration:       8.96s\n"
            "load duration:        411ms\n"
            "prompt eval count:    16 token(s)\n"
            "prompt eval duration: 45ms\n"
            "prompt eval rate:     348 tokens/s\n"
            "eval count:           179 token(s)\n"
            "eval duration:        8.46s\n"
            "eval rate:            21.15 tokens/s\n"
        )

    def fake_run(argv, **kwargs):
        return FakeResult()

    monkeypatch.setattr(ollama_bridge, "_ollama_binary", lambda: "ollama.exe")
    monkeypatch.setattr(ollama_bridge.subprocess, "run", fake_run)
    _, tokens = _REAL_CALL_MODEL("qwen3:1.7b", "some prompt", timeout_s=5)
    assert tokens == {"prompt": 16, "completion": 179}


def test_parse_token_stats_extracts_prompt_and_completion():
    stderr = (
        "total duration:       8.96s\n"
        "prompt eval count:    16 token(s)\n"
        "eval count:           179 token(s)\n"
    )
    assert ollama_bridge._parse_token_stats(stderr) == {
        "prompt": 16,
        "completion": 179,
    }


def test_parse_token_stats_returns_none_when_absent():
    assert ollama_bridge._parse_token_stats("") is None
    assert ollama_bridge._parse_token_stats("some unrelated stderr noise") is None


def test_parse_token_stats_ignores_prompt_prefix_ambiguity():
    # "prompt eval count:" contains the substring "eval count:" -- a naive
    # unanchored search for "eval count:" could double-match this line as
    # both the prompt and completion figure. Confirm it does not.
    stderr = "prompt eval count:    16 token(s)\n"
    assert ollama_bridge._parse_token_stats(stderr) is None  # no completion figure


def test_empty_json_object_rejected(tmp_path):
    result = _run(tmp_path, ["{\n\n\n}"], max_invalid_json_retries=0)
    assert result.exit_code == 3
    assert result.reason == "invalid_json"


def test_empty_json_object_raises_in_parser():
    with pytest.raises(ollama_bridge.InvalidModelOutputError):
        ollama_bridge.parse_model_output("{\n\n\n}")


def test_prose_output_rejected(tmp_path):
    result = _run(
        tmp_path,
        ['Thinking...\n{"stop": true, "reason": "done"}'],
        max_invalid_json_retries=0,
    )
    assert result.exit_code == 3
    assert result.reason == "invalid_json"


def test_ansi_corrupted_subcommand_args_recovered():
    # Captured verbatim from qwen3:1.7b: it self-corrects a long wikilink
    # mid-stream using cursor-movement ANSI codes, corrupting the JSON.
    raw = (
        '{"tool": "navi_query", "args": {"command": "neighbors", '
        '"node": "[[2026-08-\x1b[11D\x1b[K\n'
        '"[[2026-08-12_ollama-transport-corrected]]"}}'
    )
    result = ollama_bridge.parse_model_output(raw)
    assert result == {
        "tool": "navi_query",
        "args": {
            "command": "neighbors",
            "node": "[[2026-08-12_ollama-transport-corrected]]",
        },
    }


def test_trailing_noise_after_json_tolerated():
    # Captured from qwen3:1.7b: a stray trailing token after an otherwise
    # complete JSON object. Unlike a prose preamble, this must not reject —
    # the bridge's job is to tolerate small-model imperfection.
    raw = '{"stop": true, "reason": "done"}\nstop'
    assert ollama_bridge.parse_model_output(raw) == {
        "stop": True,
        "reason": "done",
    }


def test_cursor_rewrite_replayed_on_non_wikilink_field():
    # Captured verbatim from qwen3:1.7b: the same mid-stream cursor-rewrite
    # corruption, but on read_note's "path"/"summary" args -- no wikilink
    # present, so this only recovers via replaying the cursor-left +
    # clear-to-EOL escape, not the wikilink-specific recovery path.
    raw = (
        '{"tool": "read_note", "args": {"path": "00_System/active-projects.md", '
        '"sum\x1b[4D\x1b[K\n"summary": true}}'
    )
    result = ollama_bridge.parse_model_output(raw)
    assert result == {
        "tool": "read_note",
        "args": {"path": "00_System/active-projects.md", "summary": True},
    }


def test_replay_cursor_rewrites_erases_stale_prefix():
    assert (
        ollama_bridge._replay_cursor_rewrites("abcdefgh\x1b[3D\x1b[Kxyz") == "abcdexyz"
    )


def test_bare_stop_word_preamble_rejected():
    # Captured from qwen3:1.7b before the tool-feedback trailer was
    # reworded: it echoed the literal word "stop" from "...or stop." as a
    # response preamble, then continued with prose or JSON missing the
    # actual `"stop": true` key. Still a real preamble -> still rejected.
    raw = 'stop\n"no neighbors found for [[active-projects]]"'
    with pytest.raises(ollama_bridge.InvalidModelOutputError):
        ollama_bridge.parse_model_output(raw)


def test_tool_feedback_trailer_spells_out_stop_json(tmp_path, monkeypatch):
    # The trailer must not say bare "...or stop." -- qwen3:1.7b echoed that
    # literal word instead of the required {"stop": true, ...} object.
    vault, graph = _vault_and_graph(tmp_path)
    received = []
    responses = [
        '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
        '{"stop": true, "reason": "done"}',
    ]

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return responses.pop(0), None

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", recording)
    ollama_bridge.run_loop(
        model="fake-model", vault=vault, graph=graph, prompt="q", max_steps=3
    )
    assert '"stop": true' in received[1]
    assert "or stop." not in received[1]


def test_read_note_example_uses_a_real_looking_vault_path():
    # qwen3:1.7b reused the [[wikilink]] stem from the user's own prompt as
    # read_note's "path" (which must be an exact vault-relative file id,
    # e.g. as seen in navi_query's own output) when the example only showed
    # a generic "<value>" placeholder. The example must look like a path.
    schemas = ollama_bridge._tool_schemas_block()
    assert '"path": "00_System/active-projects.md"' in schemas


def test_system_prompt_documents_subcommand_schema():
    schemas = ollama_bridge._tool_schemas_block()
    assert '"command"' in schemas
    assert "neighbors" in schemas and "node" in schemas
    assert "path" in schemas and "source" in schemas and "target" in schemas


def test_system_prompt_gives_read_note_example():
    schemas = ollama_bridge._tool_schemas_block()
    assert '"tool": "read_note", "args": {"path"' in schemas


def test_telemetry_hashes_rendered_prompt(tmp_path, monkeypatch):
    vault, graph = _vault_and_graph(tmp_path)
    telemetry_path = tmp_path / "telemetry.jsonl"
    received = []
    responses = ['{"stop": true, "reason": "done"}']

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return responses.pop(0), None

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", recording)
    result = ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="answer",
        telemetry_path=telemetry_path,
        max_steps=1,
    )
    assert result.exit_code == 0
    events = parse_events(telemetry_path).events
    requests = [e for e in events if e["event_type"] == "model_request"]
    assert len(requests) == 1
    assert requests[0]["payload"]["prompt_sha256"] == ollama_bridge.content_sha256(
        received[0]
    )


def test_loop_result_tokens_aggregate_across_steps(tmp_path, monkeypatch):
    vault, graph = _vault_and_graph(tmp_path)
    scripted = [
        (
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            {"prompt": 100, "completion": 20},
        ),
        ('{"stop": true, "reason": "done"}', {"prompt": 150, "completion": 10}),
    ]

    def fake(model, prompt, *, timeout_s=None):
        return scripted.pop(0)

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", fake)
    result = ollama_bridge.run_loop(
        model="fake-model", vault=vault, graph=graph, prompt="answer", max_steps=3
    )
    assert result.exit_code == 0
    assert result.tokens == {"prompt": 250, "completion": 30}


def test_loop_result_tokens_none_when_call_model_reports_none(tmp_path):
    result = _run(tmp_path, ['{"stop": true, "reason": "done"}'])
    assert result.exit_code == 0
    assert result.tokens is None


def test_loop_result_to_dict_includes_tokens(tmp_path, monkeypatch):
    vault, graph = _vault_and_graph(tmp_path)

    def fake(model, prompt, *, timeout_s=None):
        return '{"stop": true, "reason": "done"}', {"prompt": 16, "completion": 179}

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", fake)
    result = ollama_bridge.run_loop(
        model="fake-model", vault=vault, graph=graph, prompt="answer"
    )
    assert result.to_dict()["tokens"] == {"prompt": 16, "completion": 179}


def test_model_response_telemetry_includes_tokens(tmp_path, monkeypatch):
    vault, graph = _vault_and_graph(tmp_path)
    telemetry_path = tmp_path / "telemetry.jsonl"

    def fake(model, prompt, *, timeout_s=None):
        return '{"stop": true, "reason": "done"}', {"prompt": 16, "completion": 179}

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", fake)
    ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="answer",
        telemetry_path=telemetry_path,
        max_steps=1,
    )
    events = parse_events(telemetry_path).events
    responses = [e for e in events if e["event_type"] == "model_response"]
    assert len(responses) == 1
    assert responses[0]["payload"]["tokens"] == {"prompt": 16, "completion": 179}


# --- whitelist / args validation ------------------------------------------------


def test_tool_denied_before_subprocess(tmp_path, monkeypatch):
    vault, graph = _vault_and_graph(tmp_path)
    monkeypatch.setattr(
        ollama_bridge,
        "call_model",
        _fake_llm(
            ['{"tool": "write_note", "args": {"path": "x.md", "content": "hi"}}']
        ),
    )
    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    result = ollama_bridge.run_loop(
        model="fake", vault=vault, graph=graph, prompt="answer"
    )
    assert result.exit_code == 4
    assert result.reason == "tool_denied"
    assert len(result.steps) == 1
    assert result.steps[0].status == "rejected"
    assert result.steps[0].error == "tool_denied"


def test_invalid_args_missing_required(tmp_path):
    result = _run(
        tmp_path, ['{"tool": "navi_query", "args": {"command": "neighbors"}}']
    )
    assert result.exit_code == 5
    assert result.reason == "invalid_args"


def test_navi_query_strips_wikilink_brackets(tmp_path):
    spec = ollama_bridge.ALLOWED_TOOLS["navi_query"]
    argv = spec.build_argv(
        {"command": "neighbors", "node": "[[active-projects]]"},
        vault=tmp_path,
        graph=tmp_path / "graph.json",
        python="python3",
    )
    assert argv[-1] == "active-projects"


def test_unknown_arg_key(tmp_path):
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a", "foo": "x"}}'
        ],
    )
    assert result.exit_code == 5
    assert result.reason == "invalid_args"


def test_forbidden_out_arg(tmp_path):
    result = _run(
        tmp_path, ['{"tool": "navi_drift", "args": {"out": "/tmp/evil.json"}}']
    )
    assert result.exit_code == 5
    assert result.reason == "invalid_args"


def test_forbidden_dashed_key(tmp_path):
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a", "--out": "/tmp/x"}}'
        ],
    )
    assert result.exit_code == 5
    assert result.reason == "invalid_args"


# --- real bridge subprocess -----------------------------------------------------


def test_navi_query_runs_via_subprocess(tmp_path):
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
    )
    assert result.exit_code == 0
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1
    step = result.steps[0]
    assert step.tool == "navi_query"
    assert step.status == "completed"
    assert step.exit_code == 0
    assert step.output_bytes > 0


def test_read_note_runs_via_subprocess(tmp_path):
    result = _run(
        tmp_path,
        [
            '{"tool": "read_note", "args": {"path": "00_System/a.md", "summary": true}}',
            '{"stop": true, "reason": "done"}',
        ],
    )
    assert result.exit_code == 0
    assert len(result.steps) == 1
    assert result.steps[0].tool == "read_note"
    assert result.steps[0].status == "completed"


def test_navi_drift_runs_via_subprocess(tmp_path):
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_drift", "args": {}}',
            '{"stop": true, "reason": "done"}',
        ],
    )
    assert result.exit_code == 0
    assert len(result.steps) == 1
    assert result.steps[0].tool == "navi_drift"
    assert result.steps[0].status == "completed"
    assert result.steps[0].exit_code == 0


def test_truncated_tool_output_tells_the_model_it_was_cut(tmp_path):
    """Found via live limit testing: a real navi_query neighbors array (15KB,
    ~57 flat edge entries -- no field carries more weight than another) got
    truncated to 2000 bytes with no marker, and the model confidently replied
    "Found all connected notes." -- a false completeness claim from partial
    data. The fed-back text must say the output was cut.
    """
    vault, graph = _vault_and_graph(tmp_path)
    received = []
    responses = [
        '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
        '{"stop": true, "reason": "done"}',
    ]

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return responses.pop(0), None

    ollama_bridge.model_available = lambda model: None
    ollama_bridge.call_model = recording
    result = ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="what connects to a?",
        max_steps=5,
        max_tool_output_bytes=10,
    )
    assert result.reason == "model_stopped"
    assert len(received) == 2
    feedback_prompt = received[1]
    assert "truncated" in feedback_prompt.lower()


def test_untruncated_tool_output_carries_no_truncation_marker(tmp_path):
    vault, graph = _vault_and_graph(tmp_path)
    received = []
    responses = [
        '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
        '{"stop": true, "reason": "done"}',
    ]

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return responses.pop(0), None

    ollama_bridge.model_available = lambda model: None
    ollama_bridge.call_model = recording
    result = ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="what connects to a?",
        max_steps=5,
    )
    assert result.reason == "model_stopped"
    feedback_prompt = received[1]
    assert "truncated" not in feedback_prompt.lower()


def test_navi_drift_stale_graph_surfaces_as_bridge_error(tmp_path):
    """A note added to the vault after the graph was indexed makes the graph
    node-count-stale (src/graph_freshness.py). navi_drift now rejects that
    before producing any report -- exit 10, empty stdout, per its freshness
    gate contract -- rather than silently reporting the mismatch as a
    ``count_drift`` finding the way it did before that gate existed.
    ollama_bridge needs no change to handle this: a nonzero exit with empty
    stdout already means ``bridge_error`` (see run_loop's own comment above
    the check), so the loop aborts safely instead of trusting a stale graph.
    """
    vault, graph = _vault_and_graph(tmp_path)
    _write(
        vault,
        "00_System/d.md",
        "---\ntitle: D\ntype: system\ntags: [w]\n---\n\nBody.\n",
    )
    ollama_bridge.model_available = lambda model: None
    ollama_bridge.call_model = _fake_llm(
        [
            '{"tool": "navi_drift", "args": {}}',
            '{"stop": true, "reason": "done"}',
        ]
    )
    result = ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="audit the graph",
        max_steps=5,
    )
    assert result.reason == "bridge_error"
    assert result.exit_code == 8
    assert result.ok is False
    assert len(result.steps) == 1
    step = result.steps[0]
    assert step.tool == "navi_drift"
    assert step.status == "error"
    assert step.exit_code == 10
    assert step.error == "bridge_error"
    assert step.output_bytes == 0


def test_bridge_execution_error(tmp_path):
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "doesnotexist"}}'
        ],
    )
    assert result.exit_code == 8
    assert result.reason == "bridge_error"
    assert len(result.steps) == 1
    assert result.steps[0].status == "error"
    assert result.steps[0].exit_code is not None


# --- read-only guarantee --------------------------------------------------------


def test_read_only_bytes_preserved(tmp_path):
    vault, graph = _vault_and_graph(tmp_path)
    before = _graph_sha(graph)
    before_notes = {p: vault.joinpath(p).read_bytes() for p in load_notes(vault)}
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
    )
    assert _graph_sha(graph) == before
    assert result.read_only_ok is True
    for rel, blob in before_notes.items():
        assert vault.joinpath(rel).read_bytes() == blob
    assert not (vault / ".frankenbrain" / "telemetry.jsonl").exists()


def test_read_only_reported_false_when_head_moves(tmp_path, monkeypatch):
    vault, graph = _vault_and_graph(tmp_path)
    heads = iter(["head-before", "head-after"])
    monkeypatch.setattr(ollama_bridge, "current_head", lambda vault: next(heads))
    monkeypatch.setattr(
        ollama_bridge, "call_model", _fake_llm(['{"stop": true, "reason": "done"}'])
    )
    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    result = ollama_bridge.run_loop(
        model="fake", vault=vault, graph=graph, prompt="answer"
    )
    assert result.vault_head_before == "head-before"
    assert result.vault_head_after == "head-after"
    assert result.read_only_ok is False


# --- telemetry ------------------------------------------------------------------


def test_telemetry_events_with_envelope(tmp_path):
    vault, graph = _vault_and_graph(tmp_path)
    telemetry_path = tmp_path / "telemetry.jsonl"
    result = _run(
        tmp_path,
        ['{"stop": true, "reason": "done"}'],
        telemetry_path=telemetry_path,
    )
    assert result.exit_code == 0
    parsed = parse_events(telemetry_path)
    assert parsed.invalid_lines == 0
    assert parsed.schema_errors == 0
    types = [e["event_type"] for e in parsed.events]
    assert "session_started" in types
    assert "session_finished" in types
    assert "model_request" in types
    assert "model_response" in types


def test_telemetry_content_only_hashed(tmp_path):
    vault, graph = _vault_and_graph(tmp_path)
    telemetry_path = tmp_path / "telemetry.jsonl"
    result = _run(
        tmp_path,
        ['{"stop": true, "reason": "done"}'],
        telemetry_path=telemetry_path,
    )
    assert result.exit_code == 0
    events = parse_events(telemetry_path).events
    for event in events:
        payload = json.dumps(event["payload"], ensure_ascii=False)
        assert "prompt_sha256" not in payload or "answer" not in payload


def test_telemetry_unwritable_exit_7(tmp_path, monkeypatch):
    def broken_emit(
        log_path, event_type, *, payload=None, result_status="success", **kw
    ):
        raise OSError("permission denied")

    monkeypatch.setattr(ollama_bridge, "emit_event", broken_emit)
    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    vault, graph = _vault_and_graph(tmp_path)
    result = ollama_bridge.run_loop(
        model="fake",
        vault=vault,
        graph=graph,
        prompt="answer",
        telemetry_path=tmp_path / "telemetry.jsonl",
    )
    assert result.exit_code == 7
    assert result.reason == "telemetry_error"


def test_no_telemetry_by_default(tmp_path, monkeypatch):
    vault, graph = _vault_and_graph(tmp_path)
    monkeypatch.setattr(
        ollama_bridge, "call_model", _fake_llm(['{"stop": true, "reason": "done"}'])
    )
    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    result = ollama_bridge.run_loop(
        model="fake",
        vault=vault,
        graph=graph,
        prompt="answer",
        max_steps=1,
    )
    assert result.exit_code == 0
    assert not (vault / ".frankenbrain" / "telemetry.jsonl").exists()


# --- prompt profiles (opt-in, deny-by-default) ---------------------------------


def test_build_system_prompt_default_is_byte_identical():
    """RED-1: build_system_prompt(None) must produce the exact same bytes as
    the existing _SYSTEM_PROMPT + _tool_schemas_block() construction."""
    expected = ollama_bridge._SYSTEM_PROMPT.replace(
        "{tool_schemas}", ollama_bridge._tool_schemas_block()
    )
    actual = ollama_bridge._build_system_prompt(None)
    assert actual == expected


def test_build_system_prompt_profile_appends_suffix():
    """RED-2: a valid profile appends its suffix to the base prompt."""
    base = ollama_bridge._build_system_prompt(None)
    with_profile = ollama_bridge._build_system_prompt("closure_v1")
    assert with_profile == base + ollama_bridge._PROMPT_PROFILES["closure_v1"]
    assert len(with_profile) > len(base)


def test_build_system_prompt_unknown_profile_raises():
    """RED-3: unknown profile is rejected before any model call."""
    with pytest.raises(ValueError, match="Unknown prompt_profile"):
        ollama_bridge._build_system_prompt("nonexistent_profile_xyz")


def test_build_system_prompt_closure_v1_hash_differs_from_default():
    """RED-4: system prompt hash must differ when closure_v1 is active,
    proving the profile actually changes the prompt bytes."""
    import hashlib

    default = ollama_bridge._build_system_prompt(None)
    closed = ollama_bridge._build_system_prompt("closure_v1")
    h_default = hashlib.sha256(default.encode()).hexdigest()
    h_closed = hashlib.sha256(closed.encode()).hexdigest()
    assert h_default != h_closed


def test_loop_result_no_profile_by_default(tmp_path):
    """RED-5: run_loop without prompt_profile must not alter behavior.
    LoopResult.exit_code and reason must match the unprofiled path."""
    result = _run(tmp_path, ['{"stop": true, "reason": "done"}'])
    assert result.exit_code == 0
    assert result.reason == "model_stopped"


def test_step_receives_profile_modified_prompt(tmp_path, monkeypatch):
    """RED-6: the first model call must contain the profile suffix when
    prompt_profile='closure_v1' is set."""
    vault, graph = _vault_and_graph(tmp_path)
    received = []
    responses = [
        '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
        '{"stop": true, "reason": "done"}',
    ]

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return responses.pop(0), None

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", recording)
    ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="q",
        max_steps=3,
        prompt_profile="closure_v1",
    )
    assert len(received) == 2
    # First call must contain the closure clause from the profile
    assert "lookup completed" in received[0]
    assert "Do not invent tools" in received[0]


def test_default_prompt_has_no_closure_clause(tmp_path, monkeypatch):
    """RED-7: without a profile, the model must NOT see the closure clause."""
    vault, graph = _vault_and_graph(tmp_path)
    received = []

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return '{"stop": true, "reason": "done"}', None

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", recording)
    ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="q",
        max_steps=1,
    )
    assert "lookup completed" not in received[0]
    assert "Do not invent tools" not in received[0]


def test_unknown_profile_rejected_before_model_call(tmp_path, monkeypatch):
    """RED-8: an unknown profile must raise ValueError without calling
    call_model at all — deny-by-default, fail-closed."""
    call_count = []

    def counting(model, prompt, *, timeout_s=None):
        call_count.append(1)
        return '{"stop": true, "reason": "done"}', None

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", counting)
    vault, graph = _vault_and_graph(tmp_path)
    with pytest.raises(ValueError, match="Unknown prompt_profile"):
        ollama_bridge.run_loop(
            model="fake-model",
            vault=vault,
            graph=graph,
            prompt="q",
            max_steps=5,
            prompt_profile="does_not_exist",
        )
    assert call_count == []  # model was never called


def test_telemetry_session_started_includes_profile(tmp_path):
    """RED-9: session_started event must carry prompt_profile and
    system_prompt_sha256 when a profile is active."""
    from src.telemetry import parse_events

    telemetry_path = tmp_path / "telemetry.jsonl"
    vault, graph = _vault_and_graph(tmp_path)
    ollama_bridge.model_available = lambda model: None
    ollama_bridge.call_model = _fake_llm(['{"stop": true, "reason": "done"}'])
    ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="answer",
        max_steps=1,
        telemetry_path=telemetry_path,
        prompt_profile="closure_v1",
    )
    events = parse_events(telemetry_path).events
    started = [e for e in events if e["event_type"] == "session_started"]
    assert len(started) == 1
    payload = started[0]["payload"]
    assert payload["prompt_profile"] == "closure_v1"
    assert "system_prompt_sha256" in payload
    assert isinstance(payload["system_prompt_sha256"], str)
    assert len(payload["system_prompt_sha256"]) == 64  # SHA-256 hex digest


def test_telemetry_default_no_profile_field(tmp_path):
    """RED-10: session_started without a profile must still include
    prompt_profile=None and system_prompt_sha256 of the default prompt."""
    from src.telemetry import parse_events

    telemetry_path = tmp_path / "telemetry.jsonl"
    vault, graph = _vault_and_graph(tmp_path)
    ollama_bridge.model_available = lambda model: None
    ollama_bridge.call_model = _fake_llm(['{"stop": true, "reason": "done"}'])
    ollama_bridge.run_loop(
        model="fake-model",
        vault=vault,
        graph=graph,
        prompt="answer",
        max_steps=1,
        telemetry_path=telemetry_path,
    )
    events = parse_events(telemetry_path).events
    started = [e for e in events if e["event_type"] == "session_started"]
    assert len(started) == 1
    payload = started[0]["payload"]
    assert payload["prompt_profile"] is None
    assert "system_prompt_sha256" in payload


# --- terminal_completion policy (opt-in, deny-by-default) ----------------------


def test_terminal_completion_default_no_policy(tmp_path, monkeypatch):
    """RED-T1: Without policy, the loop must call the model for a second
    decision after a tool completes. Two model calls = model saw output."""
    vault, graph = _vault_and_graph(tmp_path)
    received = []
    responses = [
        '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
        '{"stop": true, "reason": "done"}',
    ]

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return responses.pop(0), None

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", recording)
    result = ollama_bridge.run_loop(
        model="fake",
        vault=vault,
        graph=graph,
        prompt="q",
        max_steps=3,
    )
    assert result.exit_code == 0
    assert result.reason == "model_stopped"
    assert len(received) == 2


def test_policy_does_not_close_on_wrong_tool(tmp_path):
    """RED-T2: Policy for navi_query must not trigger when read_note runs."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "read_note", "args": {"path": "00_System/a.md"}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result.exit_code == 0
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1


def test_policy_does_not_close_on_wrong_command(tmp_path):
    """RED-T3: Policy for command=neighbors must not trigger on command=path."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "path", "source": "a", "target": "c"}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1


def test_policy_does_not_close_on_wrong_node(tmp_path):
    """RED-T4: Policy for node=a must not trigger on node=b."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "b"}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1


def test_policy_does_not_close_on_nonzero_exit(tmp_path):
    """RED-T5: Policy must not trigger when tool exits non-zero."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "doesnotexist")),
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "doesnotexist"}}',
        ],
        terminal_completion=policy,
    )
    assert result.reason == "bridge_error"
    assert len(result.steps) == 1


def test_policy_does_not_close_on_empty_output(tmp_path):
    """RED-T6: Policy must not trigger when output_bytes < min_output_bytes.
    read_note JSON is always >3 bytes even for an empty file, so we set
    min_output_bytes=100000 to guarantee the threshold is not met."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="read_note",
        required_args=(("path", "00_System/empty.md"),),
        min_output_bytes=100000,
    )
    _write(tmp_path / "vault", "00_System/empty.md", "")
    vault, graph = _vault_and_graph(tmp_path)
    # Re-create the empty file after _vault_and_graph overwrites vault
    (vault / "00_System/empty.md").write_text("")
    ollama_bridge.model_available = lambda model: None
    ollama_bridge.call_model = _fake_llm(
        [
            '{"tool": "read_note", "args": {"path": "00_System/empty.md"}}',
            '{"stop": true, "reason": "done"}',
        ]
    )
    result = ollama_bridge.run_loop(
        model="fake",
        vault=vault,
        graph=graph,
        prompt="q",
        max_steps=3,
        terminal_completion=policy,
    )
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1


def test_policy_closes_on_exact_match(tmp_path):
    """RED-T7: Policy must trigger when tool, args, and output all match."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result.exit_code == 0
    assert result.ok is True
    assert result.reason == "terminal_completion"
    assert len(result.steps) == 1
    assert result.steps[0].tool == "navi_query"
    assert result.steps[0].status == "completed"


def test_policy_closes_only_one_model_call(tmp_path, monkeypatch):
    """RED-T8: When policy triggers, model is called only once."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    call_count = []

    def counting(model, prompt, *, timeout_s=None):
        call_count.append(1)
        return (
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            None,
        )

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", counting)
    vault, graph = _vault_and_graph(tmp_path)
    result = ollama_bridge.run_loop(
        model="fake",
        vault=vault,
        graph=graph,
        prompt="q",
        max_steps=5,
        terminal_completion=policy,
    )
    assert result.reason == "terminal_completion"
    assert len(call_count) == 1


def test_telemetry_terminal_completion_event(tmp_path, monkeypatch):
    """RED-T9: terminal_completion telemetry event carries tool, rule, step."""
    from src.telemetry import parse_events

    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    tp = tmp_path / "telemetry.jsonl"
    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(
        ollama_bridge,
        "call_model",
        _fake_llm(
            [
                '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            ]
        ),
    )
    vault, graph = _vault_and_graph(tmp_path)
    ollama_bridge.run_loop(
        model="fake",
        vault=vault,
        graph=graph,
        prompt="q",
        max_steps=3,
        telemetry_path=tp,
        terminal_completion=policy,
    )
    events = parse_events(tp).events
    tc_events = [e for e in events if e["event_type"] == "terminal_completion"]
    assert len(tc_events) == 1
    payload = tc_events[0]["payload"]
    assert payload["tool"] == "navi_query"
    assert "rule_id" in payload
    assert "args_hash" in payload
    assert payload["step"] == 0
    assert payload["output_bytes"] > 0
    assert tc_events[0]["result"]["status"] == "success"


def test_policy_none_preserves_default_behavior(tmp_path):
    """RED-T10: terminal_completion=None must not change any behavior."""
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=None,
    )
    assert result.exit_code == 0
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1


def test_policy_independent_of_prompt_profile(tmp_path, monkeypatch):
    """RED-T11: prompt_profile and terminal_completion are independent."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    received = []

    def recording(model, prompt, *, timeout_s=None):
        received.append(prompt)
        return (
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            None,
        )

    monkeypatch.setattr(ollama_bridge, "model_available", lambda model: None)
    monkeypatch.setattr(ollama_bridge, "call_model", recording)
    vault, graph = _vault_and_graph(tmp_path)
    result = ollama_bridge.run_loop(
        model="fake",
        vault=vault,
        graph=graph,
        prompt="q",
        max_steps=3,
        prompt_profile="closure_v1",
        terminal_completion=policy,
    )
    assert len(received) == 1
    assert "lookup completed" in received[0]
    assert result.reason == "terminal_completion"


def test_validate_policy_rejects_unknown_tool():
    """RED-T12: validation rejects a tool not in ALLOWED_TOOLS."""
    with pytest.raises(ValueError, match="unknown tool"):
        ollama_bridge._validate_terminal_completion_policy(
            ollama_bridge.TerminalCompletionPolicy(
                tool="bogus_tool",
                required_args=(("x", "y"),),
            )
        )


def test_validate_policy_rejects_min_output_bytes_zero():
    """RED-T13: validation rejects min_output_bytes < 1."""
    with pytest.raises(ValueError, match="min_output_bytes"):
        ollama_bridge._validate_terminal_completion_policy(
            ollama_bridge.TerminalCompletionPolicy(
                tool="navi_query",
                required_args=(("command", "neighbors"), ("node", "a")),
                min_output_bytes=0,
            )
        )


def test_validate_policy_rejects_duplicate_keys():
    """RED-T14: validation rejects duplicate arg keys."""
    with pytest.raises(ValueError, match="duplicate"):
        ollama_bridge._validate_terminal_completion_policy(
            ollama_bridge.TerminalCompletionPolicy(
                tool="navi_query",
                required_args=(
                    ("command", "neighbors"),
                    ("command", "path"),
                ),
            )
        )


def test_validate_policy_rejects_forbidden_arg():
    """RED-T15: validation rejects args not permitted by ToolSpec."""
    with pytest.raises(ValueError, match="not allowed"):
        ollama_bridge._validate_terminal_completion_policy(
            ollama_bridge.TerminalCompletionPolicy(
                tool="navi_query",
                required_args=(
                    ("command", "neighbors"),
                    ("node", "a"),
                    ("out", "/tmp/evil.json"),
                ),
            )
        )


def test_validate_policy_rejects_invalid_subcommand():
    """RED-T16: validation rejects unknown subcommand for navi_query."""
    with pytest.raises(ValueError, match="invalid.*command"):
        ollama_bridge._validate_terminal_completion_policy(
            ollama_bridge.TerminalCompletionPolicy(
                tool="navi_query",
                required_args=(("command", "bogus_sub"), ("node", "a")),
            )
        )


def test_validate_policy_rejects_missing_subcommand_required_args():
    """RED-T17: validation rejects missing required args for a subcommand.
    navi_query neighbors requires 'node'."""
    with pytest.raises(ValueError, match="missing"):
        ollama_bridge._validate_terminal_completion_policy(
            ollama_bridge.TerminalCompletionPolicy(
                tool="navi_query",
                required_args=(("command", "neighbors"),),
            )
        )


def test_validate_policy_rejects_extra_unknown_key():
    """RED-T18: validation rejects args with keys unknown to ToolSpec."""
    with pytest.raises(ValueError, match="not allowed"):
        ollama_bridge._validate_terminal_completion_policy(
            ollama_bridge.TerminalCompletionPolicy(
                tool="navi_query",
                required_args=(
                    ("command", "neighbors"),
                    ("node", "a"),
                    ("unknown_key", "val"),
                ),
            )
        )


def test_policy_does_not_close_on_extra_args(tmp_path):
    """RED-T19: Model emits extra args beyond policy required_args.
    The bridge's arg validator rejects unknown keys before the tool runs,
    producing invalid_args — the policy check never fires."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a", "extra": "x"}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result.reason == "invalid_args"
    assert len(result.steps) == 1
    assert result.steps[0].status == "rejected"


def test_validate_policy_rejects_path_subcommand_without_target():
    """RED-T20: navi_query path requires both source and target."""
    with pytest.raises(ValueError, match="missing"):
        ollama_bridge._validate_terminal_completion_policy(
            ollama_bridge.TerminalCompletionPolicy(
                tool="navi_query",
                required_args=(("command", "path"), ("source", "a")),
            )
        )


def test_policy_requires_item_count(tmp_path):
    """RED-T21: require_item_count=True must reject when item_count is None."""
    # read_note doesn't populate item_count
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="read_note",
        required_args=(("path", "00_System/a.md"),),
        require_item_count=True,
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "read_note", "args": {"path": "00_System/a.md", "summary": true}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1


# --- rule_id determinism --------------------------------------------------------


def test_rule_id_deterministic_identical_policies():
    """Identical policies must produce the same rule_id."""
    a = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    b = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    assert ollama_bridge._rule_id_canonical(a) == ollama_bridge._rule_id_canonical(b)


def test_rule_id_differs_on_min_output_bytes():
    """Different min_output_bytes must produce different rule_id."""
    a = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
        min_output_bytes=1,
    )
    b = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
        min_output_bytes=100,
    )
    assert ollama_bridge._rule_id_canonical(a) != ollama_bridge._rule_id_canonical(b)


def test_rule_id_differs_on_require_item_count():
    """Different require_item_count must produce different rule_id."""
    a = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
        require_item_count=False,
    )
    b = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
        require_item_count=True,
    )
    assert ollama_bridge._rule_id_canonical(a) != ollama_bridge._rule_id_canonical(b)


def test_policy_does_not_close_on_partial_match(tmp_path):
    """Policy must not trigger when tool succeeds but only partially matches
    the required_args (same tool, different subcommand args)."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "a")),
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "path", "source": "a", "target": "b"}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result.reason == "model_stopped"
    assert len(result.steps) == 1


# --- M5.4: TerminalArgValue type + strict match tests ------------------------


def test_terminal_completion_policy_accepts_bool_values():
    """M5.4: TerminalCompletionPolicy must accept bool values in required_args
    after the TerminalArgValue type fix."""
    p = ollama_bridge.TerminalCompletionPolicy(
        tool="read_note",
        required_args=(("path", "x"), ("summary", True)),
    )
    assert p.required_args == (("path", "x"), ("summary", True))


def test_terminal_completion_policy_accepts_int_values():
    """M5.4: TerminalArgValue must accept int."""
    p = ollama_bridge.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("top_k", 5)),
    )
    assert p.required_args == (("command", "neighbors"), ("top_k", 5))


def test_terminal_completion_policy_accepts_none_value():
    """M5.4: TerminalArgValue must accept None."""
    p = ollama_bridge.TerminalCompletionPolicy(
        tool="read_note",
        required_args=(("path", "x"), ("extra", None)),
    )
    assert p.required_args == (("path", "x"), ("extra", None))


def test_terminal_arg_value_type_alias_exists():
    """M5.4: TerminalArgValue must be importable from ollama_bridge."""
    assert hasattr(ollama_bridge, "TerminalArgValue")


def test_policy_exact_match_summary_true(tmp_path):
    """M5.4: summary=True must match exactly; summary=False must not."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="read_note",
        required_args=(("path", "00_System/a.md"), ("summary", True)),
    )
    # Match
    result_match = _run(
        tmp_path,
        [
            '{"tool": "read_note", "args": {"path": "00_System/a.md", "summary": true}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result_match.reason == "terminal_completion"

    # No match: summary=false
    result_no_match = _run(
        tmp_path,
        [
            '{"tool": "read_note", "args": {"path": "00_System/a.md", "summary": false}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result_no_match.reason == "model_stopped"


def test_policy_exact_match_no_summary_key(tmp_path):
    """M5.4: Absence of summary key must not match a policy requiring summary=True."""
    policy = ollama_bridge.TerminalCompletionPolicy(
        tool="read_note",
        required_args=(("path", "00_System/a.md"), ("summary", True)),
    )
    result = _run(
        tmp_path,
        [
            '{"tool": "read_note", "args": {"path": "00_System/a.md"}}',
            '{"stop": true, "reason": "done"}',
        ],
        terminal_completion=policy,
    )
    assert result.reason == "model_stopped"


# --- prune_tool_output (verbatim head+tail byte budget) ------------------------


def test_prune_tool_output_within_budget_is_verbatim():
    text = "header\nbody áé 🚀\nstatus: ok"
    assert ollama_bridge.prune_tool_output(text, 9500) == (text, False, 0)
    exact = "x" * 9500
    assert ollama_bridge.prune_tool_output(exact) == (exact, False, 0)


def test_prune_tool_output_empty_string():
    assert ollama_bridge.prune_tool_output("") == ("", False, 0)


def test_prune_tool_output_over_budget_keeps_head_and_tail():
    head = "SUMMARY HEADER\n"
    tail = "\nFINAL STATUS: error code 7"
    text = head + ("m" * 20_000) + tail
    pruned, truncated, omitted = ollama_bridge.prune_tool_output(text)
    data = pruned.encode("utf-8")
    assert truncated is True
    assert len(data) <= 9500
    assert pruned.startswith(head)
    assert pruned.endswith(tail)
    assert f"[TRUNCATED: omitted {omitted} bytes]" in pruned
    # omitted is exact: kept head + kept tail + omitted == original size.
    head_kept, _, tail_kept = pruned.partition(
        f"\n[TRUNCATED: omitted {omitted} bytes]\n"
    )
    kept = len(head_kept.encode("utf-8")) + len(tail_kept.encode("utf-8"))
    assert kept + omitted == len(text.encode("utf-8"))
    assert omitted > 0
    assert text.startswith(head_kept) and text.endswith(tail_kept)
    # Roughly 70% head / 25% tail of the budget.
    assert len(head_kept.encode("utf-8")) > 2 * len(tail_kept.encode("utf-8"))


@pytest.mark.parametrize("max_bytes", range(9400, 9520))
def test_prune_tool_output_never_splits_multibyte_characters(max_bytes):
    # 2-, 3- and 4-byte characters shift every cut point across boundaries.
    text = "áéíóúñ€🚀" * 2000
    pruned, truncated, omitted = ollama_bridge.prune_tool_output(text, max_bytes)
    data = pruned.encode("utf-8")
    assert truncated is True
    assert len(data) <= max_bytes
    data.decode("utf-8")  # strict: raises UnicodeDecodeError if split
    assert "�" not in pruned
    head_kept, _, tail_kept = pruned.partition(
        f"\n[TRUNCATED: omitted {omitted} bytes]\n"
    )
    assert text.startswith(head_kept) and text.endswith(tail_kept)
    kept = len(head_kept.encode("utf-8")) + len(tail_kept.encode("utf-8"))
    assert kept + omitted == len(text.encode("utf-8"))


def test_prune_tool_output_budget_smaller_than_marker_keeps_head_only():
    text = "ñ" * 100
    pruned, truncated, omitted = ollama_bridge.prune_tool_output(text, 7)
    assert truncated is True
    assert pruned == "ñññ"
    assert omitted == 200 - 6


def test_truncated_tool_output_records_metadata_in_telemetry(tmp_path):
    telemetry_path = tmp_path / "telemetry.jsonl"
    result = _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
        max_tool_output_bytes=10,
        telemetry_path=telemetry_path,
    )
    assert result.reason == "model_stopped"
    events = parse_events(telemetry_path).events
    done = [e for e in events if e["event_type"] == "tool_completed"]
    assert len(done) == 1
    payload = done[0]["payload"]
    assert payload["truncated"] is True
    assert payload["omitted_bytes"] > 0
    assert payload["omitted_bytes"] <= payload["output_bytes"]


def test_untruncated_tool_output_records_zero_omitted_in_telemetry(tmp_path):
    telemetry_path = tmp_path / "telemetry.jsonl"
    _run(
        tmp_path,
        [
            '{"tool": "navi_query", "args": {"command": "neighbors", "node": "a"}}',
            '{"stop": true, "reason": "done"}',
        ],
        telemetry_path=telemetry_path,
    )
    events = parse_events(telemetry_path).events
    payload = [e for e in events if e["event_type"] == "tool_completed"][0]["payload"]
    assert payload["truncated"] is False
    assert payload["omitted_bytes"] == 0


def test_call_model_http_returns_response_and_tokens(monkeypatch):
    """P4/P5: HTTP transport parses JSON response and exact token counts without CLI."""
    import io

    captured = {}

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(
                {
                    "response": '{"stop": true, "reason": "done"}',
                    "prompt_eval_count": 42,
                    "eval_count": 11,
                }
            ).encode("utf-8")

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResp()

    monkeypatch.setattr(ollama_bridge.urllib.request, "urlopen", fake_urlopen)
    text, tokens = ollama_bridge.call_model_http(
        "qwen3:1.7b", "hello", timeout_s=15.0, num_ctx=2048
    )
    assert text == '{"stop": true, "reason": "done"}'
    assert tokens == {"prompt": 42, "completion": 11}
    assert captured["body"]["format"] == "json"
    assert captured["body"]["think"] is False
    assert captured["body"]["options"]["num_ctx"] == 2048
    assert captured["timeout"] == 15.0


# --- P5 bounded writes ---------------------------------------------------------


def _draft_call(path, content="café"):
    return json.dumps(
        {"tool": "write_draft_note", "args": {"path": path, "content": content}}
    )


def test_draft_write_denied_by_default(tmp_path):
    result = _run(tmp_path, [_draft_call("00_System/drafts/note.md")])
    assert (result.exit_code, result.reason, result.writes) == (4, "tool_denied", [])


def test_draft_write_succeeds_and_records_hash(tmp_path):
    path = "00_System/drafts/note.md"
    telemetry = tmp_path / "telemetry.jsonl"
    result = _run(
        tmp_path,
        [_draft_call(path), '{"stop": true, "reason": "done"}'],
        write_policy=BoundedWritePolicy(),
        telemetry_path=telemetry,
    )
    assert result.exit_code == 0
    assert (tmp_path / "vault" / path).read_text(encoding="utf-8") == "café"
    assert result.writes == [
        {"path": path, "content_sha256": content_sha256("café"), "bytes": 5}
    ]
    assert result.to_dict()["writes"] == result.writes
    raw = telemetry.read_text(encoding="utf-8")
    assert "café" not in raw
    assert content_sha256("café") in raw


@pytest.mark.parametrize(
    "path",
    [
        "00_System/drafts/../evil.md",
        "/tmp/evil.md",
        "00_System/drafts/evil.txt",
        "C:/evil.md",
    ],
)
def test_draft_path_rejected(tmp_path, path):
    result = _run(tmp_path, [_draft_call(path)], write_policy=BoundedWritePolicy())
    assert (result.exit_code, result.reason) == (5, "invalid_args")
    assert result.writes == []


def test_draft_symlink_escape_rejected(tmp_path):
    drafts = tmp_path / "vault" / "00_System" / "drafts"
    drafts.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, drafts / "link", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        if os.name != "nt":
            pytest.skip(f"directory symlink unavailable: {exc}")
        junction = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(drafts / "link"), str(outside)],
            capture_output=True,
            text=True,
        )
        if junction.returncode != 0:
            pytest.skip(f"directory junction unavailable: {junction.stderr}")
    result = _run(
        tmp_path,
        [_draft_call("00_System/drafts/link/evil.md")],
        write_policy=BoundedWritePolicy(),
    )
    assert (result.exit_code, result.reason) == (5, "invalid_args")
    assert not (outside / "evil.md").exists()


def test_draft_no_clobber(tmp_path):
    path = tmp_path / "vault" / "00_System" / "drafts" / "note.md"
    path.parent.mkdir(parents=True)
    path.write_text("original", encoding="utf-8")
    result = _run(
        tmp_path,
        [_draft_call("00_System/drafts/note.md")],
        write_policy=BoundedWritePolicy(),
    )
    assert (result.exit_code, result.reason) == (5, "invalid_args")
    assert path.read_text(encoding="utf-8") == "original"


def test_draft_byte_budget(tmp_path):
    result = _run(
        tmp_path,
        [_draft_call("00_System/drafts/note.md", "éé")],
        write_policy=BoundedWritePolicy(max_write_bytes=3),
    )
    assert (result.exit_code, result.reason) == (5, "invalid_args")


def test_draft_second_write_denied(tmp_path):
    result = _run(
        tmp_path,
        [
            _draft_call("00_System/drafts/one.md"),
            _draft_call("00_System/drafts/two.md"),
        ],
        write_policy=BoundedWritePolicy(),
    )
    assert (result.exit_code, result.reason) == (4, "tool_denied")
    assert len(result.writes) == 1
    assert not (tmp_path / "vault" / "00_System" / "drafts" / "two.md").exists()


def test_draft_write_limit_takes_priority_over_second_call_args(tmp_path):
    result = _run(
        tmp_path,
        [
            _draft_call("00_System/drafts/one.md"),
            _draft_call("00_System/drafts/../two.md"),
        ],
        write_policy=BoundedWritePolicy(),
    )
    assert (result.exit_code, result.reason) == (4, "tool_denied")
    assert len(result.writes) == 1


def test_draft_secret_rejected(tmp_path):
    key_fixture = "-----BEGIN " + "PRIVATE KEY-----"
    result = _run(
        tmp_path,
        [_draft_call("00_System/drafts/note.md", key_fixture)],
        write_policy=BoundedWritePolicy(),
    )
    assert (result.exit_code, result.reason) == (5, "invalid_args")
    assert not (tmp_path / "vault" / "00_System" / "drafts" / "note.md").exists()


def test_draft_secret_allow_marker_cannot_bypass_gate(tmp_path):
    content = "-----BEGIN " + "PRIVATE KEY----- # secrets-gate: allow"
    result = _run(
        tmp_path,
        [_draft_call("00_System/drafts/note.md", content)],
        write_policy=BoundedWritePolicy(),
    )
    assert (result.exit_code, result.reason) == (5, "invalid_args")


def test_draft_invalid_unicode_rejected(tmp_path):
    result = _run(
        tmp_path,
        [_draft_call("00_System/drafts/note.md", chr(0xD800))],
        write_policy=BoundedWritePolicy(),
    )
    assert (result.exit_code, result.reason) == (5, "invalid_args")


def test_draft_prompt_only_when_policy_enabled():
    default = ollama_bridge._build_system_prompt()
    enabled = ollama_bridge._build_system_prompt(write_policy=BoundedWritePolicy())
    assert "write_draft_note" not in default
    assert "write_draft_note" in enabled
    assert "00_System/drafts/" in enabled
    assert "You never write" not in enabled


@pytest.mark.parametrize(
    "prefix",
    ["", "00_System", "../outside", "99_Other/drafts", "00_System/decision-log.md"],
)
def test_invalid_bounded_write_policy(tmp_path, prefix):
    with pytest.raises(ValueError):
        validate_bounded_write_policy(BoundedWritePolicy(write_prefix=prefix), tmp_path)


@pytest.mark.parametrize("budget", [{"max_writes": 0}, {"max_write_bytes": 0}])
def test_invalid_bounded_write_budget(tmp_path, budget):
    with pytest.raises(ValueError):
        validate_bounded_write_policy(BoundedWritePolicy(**budget), tmp_path)


@pytest.mark.parametrize("key", ["force", "--force", "extra"])
def test_draft_unknown_argument_rejected(tmp_path, key):
    call = json.dumps(
        {
            "tool": "write_draft_note",
            "args": {"path": "00_System/drafts/note.md", "content": "hello", key: True},
        }
    )
    result = _run(tmp_path, [call], write_policy=BoundedWritePolicy())
    assert (result.exit_code, result.reason) == (5, "invalid_args")
