"""Static and behavioral contracts for D111 lane PowerShell scripts."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LANE_SCRIPT = ROOT / "bin/fbk-lane.ps1"
REGISTER_SCRIPT = ROOT / "bin/fbk-lane-register.ps1"

WINDOWS_PS = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell scheduled-task script",
)


def _read_ascii_no_bom(path: Path) -> str:
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), f"{path.name} must not have a UTF-8 BOM"
    return raw.decode("ascii")


def test_fbk_lane_ps1_static_contract():
    text = _read_ascii_no_bom(LANE_SCRIPT)
    code_only = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    assert "Split-Path -Parent $PSScriptRoot" in code_only
    assert "Set-Location" in code_only
    assert "-m src.lane_runner" in code_only
    assert "$env:PYTHONUTF8 = '1'" in code_only
    assert "ValidateSet('repair', 'learning')" in code_only
    assert code_only.index("Set-Location") < code_only.index("-m src.lane_runner")


@WINDOWS_PS
def test_fbk_lane_ps1_sets_cwd_passes_mode_and_propagates_exit_code(tmp_path):
    fake_py = tmp_path / "fakepy.cmd"
    fake_py.write_text("@echo cwd=%CD%\r\n@echo args=%*\r\n@exit /b 7\r\n")
    env = dict(os.environ, FRANKENBRAIN_PYTHON=str(fake_py))

    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(LANE_SCRIPT),
            "-Mode",
            "repair",
        ],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        env=env,
        timeout=60,
    )

    assert result.returncode == 7, result.stderr
    assert f"cwd={ROOT}".lower() in result.stdout.lower()
    assert "-P -m src.lane_runner --mode repair" in result.stdout


@WINDOWS_PS
def test_fbk_lane_ps1_missing_python_exits_1(tmp_path):
    env = dict(os.environ, FRANKENBRAIN_PYTHON=str(tmp_path / "missing.exe"))

    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(LANE_SCRIPT),
            "-Mode",
            "learning",
        ],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        env=env,
        timeout=60,
    )

    assert result.returncode == 1
    assert "Python" in result.stderr + result.stdout


def test_fbk_lane_register_ps1_static_contract():
    text = _read_ascii_no_bom(REGISTER_SCRIPT)
    lower = text.lower()
    assert "fbk-hidden.vbs" in text
    assert "FBK weekly-health" in text
    assert "Get-ScheduledTask" in text
    assert "-LogonType Interactive" in text
    assert "-RunLevel Limited" in text
    assert "-StartWhenAvailable" in text
    assert not re.search(r"-runlevel\s+highest", lower)
    assert "s4u" not in lower
    assert "password" not in lower


@WINDOWS_PS
def test_fbk_lane_register_whatif_lists_tasks_delays_and_launcher():
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(REGISTER_SCRIPT),
            "-WhatIf",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    out = result.stdout
    lower = out.lower()
    assert "FBK lane-learning" in out
    assert "FBK lane-repair" in out
    assert "fbk-hidden.vbs" in out
    assert "--delay 360" in out
    assert "--delay 420" in out
    assert "-Mode learning" in out
    assert "-Mode repair" in out
    assert "LogonType=Interactive" in out
    assert "RunLevel=Limited" in out
    assert "highest" not in lower
    assert "s4u" not in lower
    assert "password" not in lower


@pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell wrapper",
)
def test_fbk_lane_ps1_imports_lane_runner_with_real_python(tmp_path):
    """Live run 2026-12-21: `python -P` drops the cwd from sys.path, so the
    wrapper must put the repo root on PYTHONPATH or `src` is not found."""
    env = dict(os.environ, FRANKENBRAIN_PYTHON=sys.executable)
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(LANE_SCRIPT),
            "-Mode",
            "repair",
            "--help",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "--mode" in result.stdout
