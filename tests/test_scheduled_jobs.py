"""Portable scheduled jobs: parity with the PowerShell runner and safe installs."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from src import scheduled_jobs as sj

ROOT = Path(__file__).resolve().parents[1]


def _ps1_steps(job: str) -> list[tuple[str, str]]:
    """``(step name, module)`` in order, read from the PowerShell runner."""
    text = (ROOT / "bin/fbk-scheduled.ps1").read_text(encoding="utf-8")
    block = text[text.index(f"    '{job}' {{ @(") :]
    block = block[: block.index("\n        ) }")]
    steps = re.findall(r"@\{ name = '([^']+)'; args = (.+?) \}", block)
    weekly = re.search(r"\$weeklyArgs = @\('-m', '([^']+)'", text).group(1)
    return [
        (
            name,
            weekly if args == "$weeklyArgs" else re.search(r"'(src\.\w+)'", args)[1],
        )
        for name, args in steps
    ]


@pytest.mark.parametrize("job", sorted(sj.SCHEDULES))
def test_steps_match_the_powershell_runner(job, tmp_path):
    ours = [(name, args[0]) for name, args in sj.job_steps(job, tmp_path, "2026-01-05")]
    assert ours == _ps1_steps(job)


def test_only_the_windows_audit_is_missing_from_the_portable_jobs():
    text = (ROOT / "bin/fbk-scheduled.ps1").read_text(encoding="utf-8")
    jobs = set(re.findall(r"'([\w-]+)'", re.search(r"ValidateSet\((.+?)\)", text)[1]))
    assert jobs - set(sj.SCHEDULES) == {"pc-health"}


def test_upstream_watch_never_touches_tracked_files_or_installs(tmp_path):
    flat = [
        arg for _, args in sj.job_steps("upstream-watch", tmp_path, "d") for arg in args
    ]
    assert "--sync-ledger" not in flat
    assert "src.upstream_apply" not in flat


def test_run_job_reports_failures_and_keeps_going(tmp_path, monkeypatch):
    codes = iter([3, 0])
    monkeypatch.setattr(
        sj.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, next(codes), "salida\n"),
    )
    assert sj.run_job("upstream-watch", tmp_path, "2026-01-05") == 1
    report = (tmp_path / "reports/upstream-watch-2026-01-05.md").read_text("utf-8")
    assert "**1 paso(s) con fallo: revisar.**" in report
    assert "upstream_prepare - FALLO (exit 3)" in report
    assert "harvest_refresh - OK" in report
    assert "failed=1" in (tmp_path / "fbk-scheduled.log").read_text("utf-8")


def test_systemd_units_quote_the_path_and_catch_up_missed_runs():
    units = sj.systemd_units("upstream-watch", Path("/srv/my repo%1"))
    service = units["fbk-upstream-watch.service"]
    assert 'ExecStart="/srv/my repo%%1/bin/fbk" scheduled_jobs run' in service
    assert "Persistent=true" in units["fbk-upstream-watch.timer"]


def test_linux_install_writes_units_then_enables_timers(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(sj.subprocess, "run", lambda argv, **kw: calls.append(argv))
    sj.install(["upstream-watch"], dry_run=False, platform="linux")
    assert (tmp_path / "systemd/user/fbk-upstream-watch.timer").is_file()
    assert calls[0][-1] == "daemon-reload"
    assert calls[1][2:] == ["enable", "--now", "fbk-upstream-watch.timer"]


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_dry_run_changes_nothing(platform, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(sj.subprocess, "run", lambda *a, **k: pytest.fail("ran"))
    sj.install(["upstream-watch"], dry_run=True, platform=platform)
    assert "upstream-watch" in capsys.readouterr().out
    assert not list(tmp_path.iterdir())


def test_windows_script_escapes_quotes_and_stays_unprivileged():
    script = sj.windows_script("upstream-watch", Path("C:/it's here"))
    assert "it''s here" in script
    assert "-RunLevel Limited" in script


def test_unknown_job_is_rejected():
    with pytest.raises(SystemExit):
        sj.main(["install", "nope", "--dry-run"])


def test_cli_runs_as_a_module():
    done = subprocess.run(
        [sys.executable, "-m", "src.scheduled_jobs", "install", "--dry-run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert "upstream-watch" in done.stdout
