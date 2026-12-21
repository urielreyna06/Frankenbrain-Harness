"""bin/fbk-harness-sync-auto.ps1 must run python from the repo root.

The scheduled task starts in System32, so `python -m src.harness_sync` only
resolves when the script sets the working directory itself.
"""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/fbk-harness-sync-auto.ps1"

pytestmark = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None,
    reason="Windows PowerShell scheduled-task script",
)


def test_sync_runs_python_from_repo_root(tmp_path):
    if not (ROOT / ".frankenbrain/frankenbrain-harness/.git").exists():
        pytest.skip("harness mirror not initialized in this checkout")
    fake_py = tmp_path / "fakepy.cmd"
    fake_py.write_text("@echo cwd=%CD%\r\n@exit /b 1\r\n")
    state = tmp_path / "state"
    env = dict(
        os.environ,
        FRANKENBRAIN_PYTHON=str(fake_py),
        FBK_STATE_DIR=str(state),
    )
    env.pop("FBK_HARNESS_SYNC_DISABLE", None)

    result = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(SCRIPT),
        ],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        env=env,
        timeout=60,
    )

    assert result.returncode == 1
    log = (state / "harness-sync.log").read_text(encoding="utf-8-sig")
    assert f"cwd={ROOT}".lower() in log.lower()


def test_hidden_launcher_propagates_exit_code():
    """Scheduled tasks run through bin/fbk-hidden.vbs; failures must surface."""
    result = subprocess.run(
        [
            "wscript.exe",
            "//B",
            "//NoLogo",
            str(ROOT / "bin/fbk-hidden.vbs"),
            "powershell.exe",
            "-NoProfile",
            "-Command",
            "exit 7",
        ],
        timeout=60,
    )
    assert result.returncode == 7


def test_hidden_launcher_delay_staggers_start():
    """--delay N waits N seconds before launching, then still propagates."""
    start = time.monotonic()
    result = subprocess.run(
        [
            "wscript.exe",
            "//B",
            "//NoLogo",
            str(ROOT / "bin/fbk-hidden.vbs"),
            "--delay",
            "2",
            "powershell.exe",
            "-NoProfile",
            "-Command",
            "exit 5",
        ],
        timeout=60,
    )
    assert result.returncode == 5
    assert time.monotonic() - start >= 2
