"""T20: runtime/contracts separation tests.

M04/TD12: ``terminal_contracts`` imported types from ``ollama_bridge`` (the
runtime). T20 extracts neutral contracts into ``src.contracts``, keeps
``ollama_bridge`` re-exporting them (stable imports + CLI shim), and keeps the
tool policy (``ALLOWED_TOOLS``) identical.

Verified here:
- ``src.contracts`` imports WITHOUT pulling in the runtime.
- ``ollama_bridge`` re-exports the same objects (identity, not copies).
- ``terminal_contracts`` no longer depends on the runtime.
- The tool policy is the same object in both modules.
- Contract behavior (validation, terminal completion, rule id) is preserved.
- The CLI entry point (``python -m src.ollama_bridge``) still works.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src import contracts
from src import ollama_bridge
from src import terminal_contracts
from src.telemetry import content_sha256

REPO_ROOT = Path(__file__).resolve().parents[1]


def _fresh_interpreter(code: str) -> subprocess.CompletedProcess:
    env = {"PYTHONPATH": str(REPO_ROOT)}
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=REPO_ROOT,
        timeout=60,
    )


def test_contracts_importable_without_runtime() -> None:
    completed = _fresh_interpreter(
        "import sys; import src.contracts; "
        "assert 'src.ollama_bridge' not in sys.modules, 'runtime leaked in'"
    )
    assert completed.returncode == 0, completed.stderr


def test_contracts_expose_contract_surface() -> None:
    for name in (
        "BridgeError",
        "ModelUnavailableError",
        "InvalidModelOutputError",
        "ToolDeniedError",
        "InvalidArgsError",
        "ModelTimeoutError",
        "TelemetryError",
        "ToolSpec",
        "TerminalCompletionPolicy",
        "TerminalArgValue",
        "Step",
        "LoopResult",
        "ALLOWED_TOOLS",
    ):
        assert hasattr(contracts, name), f"contracts missing {name}"


def test_ollama_bridge_reexports_contracts_identity() -> None:
    for name in (
        "BridgeError",
        "ToolSpec",
        "TerminalCompletionPolicy",
        "TerminalArgValue",
        "Step",
        "LoopResult",
    ):
        assert getattr(ollama_bridge, name) is getattr(contracts, name), name


def test_terminal_contracts_uses_contracts_not_runtime() -> None:
    completed = _fresh_interpreter(
        "import sys; import src.terminal_contracts; "
        "assert 'src.ollama_bridge' not in sys.modules, 'runtime leaked in'"
    )
    assert completed.returncode == 0, completed.stderr
    assert (
        terminal_contracts.TerminalCompletionPolicy
        is contracts.TerminalCompletionPolicy
    )


def test_tool_policy_identical() -> None:
    assert ollama_bridge.ALLOWED_TOOLS is contracts.ALLOWED_TOOLS
    assert set(ollama_bridge.ALLOWED_TOOLS) == {"navi_query", "read_note", "navi_drift"}


def test_rule_id_canonical_stable() -> None:
    policy = contracts.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "00_System/session-pack.md")),
        min_output_bytes=1,
        require_item_count=True,
    )
    expected = content_sha256(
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
    assert contracts._rule_id_canonical(policy) == expected


def test_validate_policy_behavior_preserved() -> None:
    with pytest.raises(ValueError):
        contracts._validate_terminal_completion_policy(
            contracts.TerminalCompletionPolicy(tool="not_a_tool", required_args=())
        )


def test_check_terminal_completion_behavior_preserved() -> None:
    step = contracts.Step(
        index=0, tool="navi_query", status="completed", exit_code=0, output_bytes=10
    )
    policy = contracts.TerminalCompletionPolicy(
        tool="navi_query",
        required_args=(("command", "neighbors"), ("node", "x")),
    )
    assert contracts._check_terminal_completion(
        policy, step, {"command": "neighbors", "node": "x"}
    )
    assert not contracts._check_terminal_completion(policy, step, {"command": "path"})


def test_cli_module_still_runs() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "src.ollama_bridge", "--help"],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(REPO_ROOT)},
        cwd=REPO_ROOT,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert "usage" in completed.stdout.lower()


def test_scheduler_imports_stable() -> None:
    completed = _fresh_interpreter(
        "import src.scheduler; "
        "from src.ollama_bridge import LoopResult, Step, run_loop; "
        "assert LoopResult is src.contracts.LoopResult"
    )
    assert completed.returncode == 0, completed.stderr
