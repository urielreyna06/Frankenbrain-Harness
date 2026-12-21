"""Static PowerShell/CMD contract; does not execute pwsh."""

from pathlib import Path

CORE = Path(__file__).parents[1]


def test_powershell_launcher_contract():
    script = (CORE / "bin/fbk.ps1").read_text(encoding="utf-8")
    for fragment in (
        "#requires -Version 7.0",
        "$env:FRANKENBRAIN_CORE",
        "$env:FRANKENBRAIN_PYTHON",
        "$PSScriptRoot",
        r".venv\Scripts\python.exe",
        "'-h'",
        "'--help'",
        "'root'",
        "'^[a-z][a-z0-9_]*$'",
        "-cnotmatch",
        '"src/$bridge.py"',
        "-PathType Leaf",
        "invalid bridge name:",
        "unknown bridge:",
        "python not found:",
        "exit 2",
        "exit 0",
        '$env:PYTHONPATH = "$core;$env:PYTHONPATH"',
        '& $pythonBin -P -m "src.$bridge" @bridgeArgs',
        "exit $LASTEXITCODE",
    ):
        assert fragment in script, fragment
    assert "Set-Location" not in script


def test_cmd_forwards_all_arguments_to_powershell():
    lines = (CORE / "bin/fbk.cmd").read_text(encoding="utf-8").splitlines()
    assert lines == ['@pwsh -NoProfile -File "%~dp0fbk.ps1" %*']


def test_delegate_and_work_launchers_mirror_bash_modules():
    # D088: each Windows launcher runs the same module as its bash twin.
    for name, module in (
        ("fbk-delegate", "src.delegate_dispatch"),
        ("fbk-work", "src.workload_run"),
    ):
        assert f"-m {module}" in (CORE / f"bin/{name}").read_text(encoding="utf-8")
        script = (CORE / f"bin/{name}.ps1").read_text(encoding="utf-8")
        for fragment in (
            "#requires -Version 7.0",
            "$env:FRANKENBRAIN_CORE",
            "$env:FRANKENBRAIN_PYTHON",
            r".venv\Scripts\python.exe",
            '"$core;$env:PYTHONPATH"',
            f"& $pythonBin -P -m {module} @args",
            "exit $LASTEXITCODE",
            "$env:PYTHONPATH = $previousPythonPath",
        ):
            assert fragment in script, (name, fragment)
        assert "Set-Location" not in script
        lines = (CORE / f"bin/{name}.cmd").read_text(encoding="utf-8").splitlines()
        assert lines == [f'@pwsh -NoProfile -File "%~dp0{name}.ps1" %*']


def test_windows_bootstrap_and_launcher_precedence():
    for path in ("bin/fbk.ps1", "bootstrap.ps1"):
        script = (CORE / path).read_text(encoding="utf-8")
        assert (
            script.index("$env:FRANKENBRAIN_PYTHON")
            < script.index("$env:LOCALAPPDATA")
            < script.index(r".venv\Scripts\python.exe")
        )
