"""Codex hook manifest and native Windows dispatcher contracts."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hooks import codex_hook

ROOT = Path(__file__).resolve().parents[1]
DISPATCHER = ROOT / "hooks/codex_hook.py"
PAYLOAD = json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}})


def test_codex_manifest_uses_portable_dispatcher():
    hooks = json.loads((ROOT / "hooks/codex-hooks.json").read_text())["hooks"]
    commands = [
        hook["command"]
        for entries in hooks.values()
        for entry in entries
        for hook in entry["hooks"]
    ]
    assert len(commands) == 5
    assert all(
        command.startswith('python "$PLUGIN_ROOT/hooks/codex_hook.py" ')
        for command in commands
    )
    assert all(not command.startswith("bash ") for command in commands)
    assert all("FRANKENBRAIN_HARNESS=codex " not in command for command in commands)


def test_hardstop_dispatches_with_native_python(tmp_path):
    env = dict(os.environ, FRANKENBRAIN_CORE=str(ROOT))
    result = subprocess.run(
        [sys.executable, str(DISPATCHER), "hardstop", "codex"],
        input=PAYLOAD,
        text=True,
        capture_output=True,
        cwd=tmp_path,
        env=env,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["permissionDecision"] == "deny"


def test_windows_git_bash_ignores_system32_launcher(tmp_path, monkeypatch):
    fake_wsl = tmp_path / "Windows/System32/bash.exe"
    fake_wsl.parent.mkdir(parents=True)
    fake_wsl.touch()
    monkeypatch.setattr(codex_hook.shutil, "which", lambda name: str(fake_wsl))
    monkeypatch.setattr(codex_hook.Path, "is_file", lambda self: self == fake_wsl)
    assert codex_hook.find_git_bash(windows=True, candidates=()) is None


def test_hardstop_internal_error_fails_closed(monkeypatch, capsys):
    monkeypatch.setattr(
        codex_hook,
        "run_hardstop",
        lambda *args: (_ for _ in ()).throw(OSError("broken")),
    )
    assert codex_hook.main(["hardstop", "codex"]) == 0
    assert json.loads(capsys.readouterr().out)["permissionDecision"] == "deny"


@pytest.mark.skipif(os.name != "nt", reason="needs Windows PowerShell")
def test_weekly_schedule_has_review_and_missing_python_fails_cleanly(tmp_path):
    script = ROOT / "bin/fbk-scheduled.ps1"
    assert "src.weekly_review" in script.read_text()
    env = dict(
        os.environ,
        FRANKENBRAIN_PYTHON=str(tmp_path / "missing.exe"),
        FBK_STATE_DIR=str(tmp_path / "state"),
    )
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "RemoteSigned",
            "-File",
            str(script),
            "weekly-health",
        ],
        text=True,
        capture_output=True,
        env=env,
        timeout=30,
    )
    assert result.returncode != 0
    assert "Python" in result.stderr + result.stdout


def test_learning_collect_promotes_drafts():
    script = (ROOT / "bin/fbk-scheduled.ps1").read_text()
    start = script.index("'learning-collect' {")
    end = script.index("'security-check'", start)
    block = script[start:end]
    assert "'-m', 'src.learning_capture', '--promote-drafts'" in block
    assert block.index("--collect") < block.index("--promote-drafts")


def test_hardstop_allow_path_returns_empty_stdout_and_zero_exit():
    """Advisor gate r1 fix: benign allowed commands must return exit 0 with empty stdout."""
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "echo ok"}})
    proc = subprocess.run(
        [sys.executable, str(ROOT / "hooks/codex_hook.py"), "hardstop"],
        input=payload,
        text=True,
        capture_output=True,
        cwd=ROOT,
        timeout=15,
    )
    assert proc.returncode == 0
    assert proc.stdout == ""


def test_resolve_python_prefers_linux_venv(tmp_path, monkeypatch):
    monkeypatch.delenv("FRANKENBRAIN_PYTHON", raising=False)
    venv_py = tmp_path / ".venv/bin/python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("", encoding="utf-8")
    assert codex_hook.resolve_python(tmp_path, windows=False) == str(venv_py)


def test_resolve_python_prefers_windows_venv_then_localappdata(tmp_path, monkeypatch):
    monkeypatch.delenv("FRANKENBRAIN_PYTHON", raising=False)
    local_app = tmp_path / "local"
    fallback_py = local_app / "frankenbrain/venv/Scripts/python.exe"
    fallback_py.parent.mkdir(parents=True)
    fallback_py.write_text("", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    assert codex_hook.resolve_python(tmp_path, windows=True) == str(fallback_py)

    repo_py = tmp_path / ".venv/Scripts/python.exe"
    repo_py.parent.mkdir(parents=True)
    repo_py.write_text("", encoding="utf-8")
    assert codex_hook.resolve_python(tmp_path, windows=True) == str(repo_py)


def test_resolve_python_honors_env_override_and_fallback(tmp_path, monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("FRANKENBRAIN_PYTHON", raising=False)
    assert codex_hook.resolve_python(tmp_path, windows=False) == sys.executable

    custom = tmp_path / "custom-python"
    custom.write_text("", encoding="utf-8")
    monkeypatch.setenv("FRANKENBRAIN_PYTHON", str(custom))
    assert codex_hook.resolve_python(tmp_path, windows=False) == str(custom)
