"""The test runner must not accidentally validate WSL instead of Windows."""

from pathlib import Path, PureWindowsPath

from tests import hook_shell_support as shell


def test_windows_selects_git_bash_even_when_path_bash_is_wsl(monkeypatch):
    monkeypatch.setattr(shell.sys, "platform", "win32")
    monkeypatch.setattr(
        shell.shutil,
        "which",
        lambda name: {
            "git": "C:/custom Git/cmd/git.exe",
            "bash": "C:/Windows/System32/bash.exe",
        }.get(name),
    )
    monkeypatch.setattr(
        Path, "is_file", lambda path: path.as_posix() == "C:/custom Git/bin/bash.exe"
    )

    assert Path(shell.bash_executable()).as_posix() == "C:/custom Git/bin/bash.exe"


def test_windows_script_path_keeps_spaces_without_a_drive_colon(monkeypatch):
    monkeypatch.setattr(shell.sys, "platform", "win32")
    assert shell.shell_path(PureWindowsPath("C:/live core/hooks/hardstop")) == (
        "/c/live core/hooks/hardstop"
    )
