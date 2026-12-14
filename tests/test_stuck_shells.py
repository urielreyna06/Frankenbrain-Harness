"""Behavior of the report-only stuck shell hook."""

import importlib.util
import json
from pathlib import Path

HOOK = Path(__file__).parents[1] / "hooks" / "stuck-shells.py"
SPEC = importlib.util.spec_from_file_location("stuck_shells", HOOK)
stuck_shells = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(stuck_shells)


def test_reports_old_bash_wait_loop_and_self_matching_pgrep():
    command = (
        "source shell-snapshots/snapshot-bash-123-abc.sh && "
        "eval 'until pgrep -f \"my-worker\"; do sleep 5; done' < /dev/null"
    )
    found = stuck_shells.find_stuck_shells([(42, 100.0, command)], 2000.0, 1800)
    assert len(found) == 1
    assert "PID 42" in found[0]
    assert "session snapshot abc" in found[0]
    assert "pgrep -f matches its own command line" in found[0]


def test_reports_old_powershell_wait_loop():
    command = "powershell -Command while ($true) { Start-Sleep -Seconds 5 }"
    found = stuck_shells.find_stuck_shells([(43, 100.0, command)], 2000.0, 1800)
    assert len(found) == 1
    assert "PID 43" in found[0]


def test_ignores_recent_loops_and_unrelated_processes():
    processes = [
        (1, 1900.0, "shell-snapshots/snapshot-bash-1-x.sh until x; do sleep 5; done"),
        (2, 100.0, "python worker.py"),
    ]
    assert stuck_shells.find_stuck_shells(processes, 2000.0, 1800) == []


def test_no_stuck_shells_prints_nothing(monkeypatch, capsys):
    monkeypatch.setattr(stuck_shells, "iter_processes", lambda: iter(()))
    stuck_shells.main()
    assert capsys.readouterr().out == ""


def test_parses_windows_cim_json_without_live_processes(monkeypatch):
    class Result:
        stdout = json.dumps(
            [
                {
                    "ProcessId": 7,
                    "CreationDate": "2026-12-12T10:00:00-05:00",
                    "CommandLine": "bash shell-snapshots/snapshot-bash-2-x.sh while x; do sleep 1; done",
                },
                {"ProcessId": 8, "CreationDate": None, "CommandLine": None},
            ]
        )

    monkeypatch.setattr(stuck_shells.subprocess, "run", lambda *a, **kw: Result())
    processes = list(stuck_shells.iter_windows_processes())
    assert len(processes) == 1
    assert processes[0][0] == 7
    assert processes[0][2].startswith("bash shell-snapshots")


def test_windows_query_failure_is_empty(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("CIM unavailable")

    monkeypatch.setattr(stuck_shells.subprocess, "run", fail)
    assert list(stuck_shells.iter_windows_processes()) == []


def test_parses_powershell_5_json_date(monkeypatch):
    class Result:
        stdout = json.dumps(
            {
                "ProcessId": 9,
                "CreationDate": "/Date(1797105530219)/",
                "CommandLine": "powershell while ($true) { Start-Sleep 5 }",
            }
        )

    monkeypatch.setattr(stuck_shells.subprocess, "run", lambda *a, **kw: Result())
    assert list(stuck_shells.iter_windows_processes()) == [
        (9, 1797105530.219, "powershell while ($true) { Start-Sleep 5 }")
    ]
