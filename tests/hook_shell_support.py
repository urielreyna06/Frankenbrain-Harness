"""Run shell contracts in native Git Bash on Windows, never the WSL shim."""

import os
import shutil
import sys
from pathlib import Path

import pytest


def bash_executable() -> str:
    if sys.platform != "win32":
        bash = shutil.which("bash")
        if bash is None:
            pytest.skip("bash is required to execute the shell hook")
        return bash

    # PATH can resolve bash.exe to Windows/System32 (the WSL launcher).
    # Find the shell shipped beside Git, including custom/per-user installs.
    git = shutil.which("git")
    roots = ([Path(git).parent.parent] if git else []) + [
        Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git",
        Path(os.environ.get("LOCALAPPDATA", "C:/Users/Default/AppData/Local"))
        / "Programs/Git",
    ]
    for root in roots:
        for relative in ("bin/bash.exe", "usr/bin/bash.exe"):
            candidate = root / relative
            if candidate.is_file():
                return str(candidate)
    pytest.fail("Native wrapper tests require Git for Windows bash.exe")


def shell_path(path: Path) -> str:
    """Git Bash source/script arguments use /c/...; Python keeps C:/... ."""
    value = path.as_posix()
    if sys.platform == "win32" and len(value) > 2 and value[1] == ":":
        return f"/{value[0].lower()}{value[2:]}"
    return value
