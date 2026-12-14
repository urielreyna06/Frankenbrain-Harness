"""The log-skill-use.sh hook must record into the resolved vault (A5)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from tests.hook_shell_support import bash_executable, shell_path

CORE = Path(__file__).parents[1]
HOOK = CORE / ".claude" / "hooks" / "log-skill-use.sh"

PAYLOAD = json.dumps(
    {
        "session_id": "sess-1",
        "hook_event_name": "PostToolUse",
        "tool_name": "Skill",
        "tool_input": {"skill": "council"},
    }
)


def _run_hook(**env: str) -> subprocess.CompletedProcess[str]:
    environment = {k: v for k, v in os.environ.items() if k != "SKILLS_LOG_PATH"}
    environment.update(
        FRANKENBRAIN_ROOT=CORE.as_posix(),
        FRANKENBRAIN_CORE=CORE.as_posix(),
        FRANKENBRAIN_PYTHON=Path(sys.executable).as_posix(),
    )
    environment.pop("PYTHONPATH", None)
    environment.update(env)
    return subprocess.run(
        [bash_executable(), shell_path(HOOK)],
        input=PAYLOAD,
        env=environment,
        text=True,
        capture_output=True,
        timeout=60,
    )


def _make_vault(root: Path) -> Path:
    (root / "00_System").mkdir(parents=True)
    return root


def test_default_log_is_the_resolved_vault(tmp_path):
    vault = _make_vault(tmp_path / "vault")

    result = _run_hook(VAULT_ROOT=str(vault))

    log = vault / "30_Skills" / "usage.jsonl"
    assert result.returncode == 0
    event = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert "council" in json.dumps(event)


def test_explicit_log_path_still_wins(tmp_path):
    vault = _make_vault(tmp_path / "vault")
    explicit = tmp_path / "elsewhere" / "usage.jsonl"

    _run_hook(VAULT_ROOT=str(vault), SKILLS_LOG_PATH=str(explicit))

    assert explicit.is_file()
    assert not (vault / "30_Skills" / "usage.jsonl").exists()


def test_hook_exits_zero_when_the_vault_is_broken(tmp_path):
    result = _run_hook(VAULT_ROOT=str(tmp_path / "missing"))

    assert result.returncode == 0
    assert not (tmp_path / "missing").exists()
