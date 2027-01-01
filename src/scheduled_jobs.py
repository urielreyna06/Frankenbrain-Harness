"""Run and install the deterministic FBK jobs on Linux and Windows.

``run <job>`` is the portable twin of ``bin/fbk-scheduled.ps1``: same steps,
same report names, no language-model agent, no commit and no push. Linux uses
it from ``systemd --user``; Windows keeps the PowerShell runner, whose steps
are held equal to these by ``tests/test_scheduled_jobs.py``.

``install`` registers jobs for the current user: ``systemd --user`` timers on
Linux, Task Scheduler on Windows. The default job, ``upstream-watch``, only
reads GitHub and writes gitignored reports, so it is safe in any clone.

``pc-health`` stays in the PowerShell runner only: ``src.pc_health_audit``
reads Windows counters through CIM and has no Linux equivalent.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from src.learning_capture import state_dir

ROOT = Path(__file__).resolve().parents[1]
STEP_TIMEOUT = 3600
TAIL_LINES = 40
DEFAULT_JOB = "upstream-watch"

#: job -> (systemd OnCalendar, PowerShell trigger arguments, start delay in s)
SCHEDULES: dict[str, tuple[str, str, int]] = {
    "upstream-watch": (
        "Mon *-*-* 08:30:00",
        "-Weekly -DaysOfWeek Monday -At 08:30",
        180,
    ),
    "weekly-health": (
        "Mon *-*-* 08:30:00",
        "-Weekly -DaysOfWeek Monday -At 08:30",
        180,
    ),
    "learning-collect": ("*-*-* 21:00:00", "-Daily -At 21:00", 300),
    "security-check": ("*-*-* 08:30:00", "-Daily -At 08:30", 120),
    "plugin-sync": ("*-*-* 08:30:00", "-Daily -At 08:30", 360),
}


def job_steps(job: str, state: Path, today: str) -> list[tuple[str, list[str]]]:
    """``(name, python -m arguments)`` for each step of *job*."""
    reports = state / "reports"
    vault = ROOT / "vault"
    if job == "upstream-watch":
        # No --sync-ledger: the ledger is tracked, and a dirty clone cannot pull.
        return [
            ("upstream_prepare", ["src.upstream_prepare"]),
            ("harvest_refresh", ["src.harvest_refresh", "--fail-on-untriaged"]),
        ]
    if job == "weekly-health":
        return [
            ("vault_graph (rebuild)", ["src.vault_graph", "--no-telemetry"]),
            ("fbk status", ["src.status"]),
            ("local_ci --fast", ["src.local_ci", "--fast"]),
            ("upstream_prepare", ["src.upstream_prepare"]),
            (
                "upstream_apply auto-low-risk",
                ["src.upstream_apply", "--auto-low-risk", "--author", "muse"],
            ),
            (
                "harvest_refresh (D012)",
                ["src.harvest_refresh", "--fail-on-untriaged", "--sync-ledger"],
            ),
            (
                "local_draft_measure (D061)",
                [
                    "src.local_draft_measure",
                    "--commits",
                    "8",
                    "--skip-if-unreachable",
                    "--out",
                    str(reports / f"local-draft-measure-{today}.json"),
                ],
            ),
            (
                "weekly_review (B5)",
                [
                    "src.weekly_review",
                    "--transcripts",
                    str(Path.home() / ".claude/projects"),
                    "--vault",
                    str(vault),
                    "--usage-log",
                    str(state / "usage.jsonl"),
                    "--lesson-store",
                    str(vault / "10_Specs/arquitectura/lesson-memory.json"),
                ],
            ),
        ]
    if job == "learning-collect":
        return [
            ("learn_collect --collect", ["src.learn_collect", "--collect"]),
            ("learning inbox (pending)", ["src.learning_capture", "--count"]),
            (
                "learning promote-drafts (rule_candidate)",
                ["src.learning_capture", "--promote-drafts"],
            ),
        ]
    if job == "security-check":
        return [
            (
                "security_check",
                [
                    "src.security_check",
                    "--summarize",
                    "--model",
                    "qwen3.5:4b",
                    "--out",
                    str(reports / f"security-check-{today}.md"),
                ],
            )
        ]
    if job == "plugin-sync":
        return [("orca_plugin_sync", ["src.orca_plugin_sync"])]
    raise ValueError(f"unknown job: {job}")


def run_job(job: str, state: Path | None = None, today: str | None = None) -> int:
    """Run every step, write the report and return the number of failed steps."""
    state = state or state_dir()
    today = today or datetime.now().strftime("%Y-%m-%d")
    reports = state / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    body: list[str] = []
    failed = 0
    for name, args in job_steps(job, state, today):
        start = time.monotonic()
        try:
            done = subprocess.run(
                [sys.executable, "-m", *args],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=STEP_TIMEOUT,
            )
            code, out = done.returncode, done.stdout
        except (OSError, subprocess.SubprocessError) as exc:
            code, out = 1, str(exc)
        failed += code != 0
        mark = "OK" if code == 0 else f"FALLO (exit {code})"
        seconds = int(time.monotonic() - start)
        tail = "\n".join(out.rstrip().splitlines()[-TAIL_LINES:])
        body += [f"## {name} - {mark}, {seconds}s", "", "```", tail, "```", ""]
        print(f"{name}: {mark}")
    summary = (
        f"**{failed} paso(s) con fallo: revisar.**"
        if failed
        else "Todos los pasos terminaron con exit 0."
    )
    runner = f"Runner: `src.scheduled_jobs run {job}` (determinista, sin agente)."
    # security_check already writes <job>-<date>.md itself.
    suffix = ".run.md" if job == "security-check" else ".md"
    report = reports / f"{job}-{today}{suffix}"
    report.write_text(
        "\n".join([f"# FBK {job} - {today}", "", summary, "", runner, "", *body]),
        encoding="utf-8",
    )
    stamp = datetime.now().isoformat(timespec="seconds")
    with (state / "fbk-scheduled.log").open("a", encoding="utf-8") as log:
        log.write(f"{stamp} {job} failed={failed} report={report}\n")
    print(f"informe: {report}")
    return failed


def systemd_units(job: str, root: Path) -> dict[str, str]:
    """Unit file name -> content for *job*. ``%`` is a systemd specifier."""
    calendar = SCHEDULES[job][0]
    path = root.as_posix().replace("%", "%%")
    service = f"""[Unit]
Description=FBK {job}

[Service]
Type=oneshot
WorkingDirectory={path}
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart="{path}/bin/fbk" scheduled_jobs run {job}
TimeoutStartSec=70min
"""
    timer = f"""[Unit]
Description=FBK {job} timer

[Timer]
OnCalendar={calendar}
Persistent=true
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target
"""
    return {f"fbk-{job}.service": service, f"fbk-{job}.timer": timer}


def windows_script(job: str, root: Path) -> str:
    """PowerShell that registers *job* like the existing FBK tasks."""
    _, trigger, delay = SCHEDULES[job]
    base = str(root).replace("'", "''")
    return f"""$ErrorActionPreference = 'Stop'
$root = '{base}'
$arguments = '//B //NoLogo "{{0}}\\bin\\fbk-hidden.vbs" --delay {delay} powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{{0}}\\bin\\fbk-scheduled.ps1" {job}' -f $root
$action = New-ScheduledTaskAction -Execute 'wscript.exe' -Argument $arguments
$trigger = New-ScheduledTaskTrigger {trigger}
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 70)
Register-ScheduledTask -TaskName 'FBK {job}' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
"""


def _unit_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "systemd" / "user"


def _powershell(script: str) -> None:
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", "-"],
        input=script,
        text=True,
        check=True,
        timeout=120,
    )


def install(jobs: list[str], *, dry_run: bool, platform: str = sys.platform) -> None:
    """Register *jobs* for the current user. Running it again is harmless."""
    for job in jobs:
        if platform == "win32":
            script = windows_script(job, ROOT)
            if dry_run:
                print(script)
            else:
                _powershell(script)
            continue
        for name, text in systemd_units(job, ROOT).items():
            target = _unit_dir() / name
            if dry_run:
                print(f"# {target}\n{text}")
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
    if not dry_run and platform != "win32":
        systemctl = ["systemctl", "--user"]
        subprocess.run([*systemctl, "daemon-reload"], check=True, timeout=60)
        for job in jobs:
            subprocess.run(
                [*systemctl, "enable", "--now", f"fbk-{job}.timer"],
                check=True,
                timeout=60,
            )
    if not dry_run:
        print("instalado: " + ", ".join(jobs))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run or install FBK scheduled jobs.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Run one job now.")
    run.add_argument("job", choices=sorted(SCHEDULES))
    setup = commands.add_parser("install", help="Schedule jobs for this user.")
    setup.add_argument("jobs", nargs="*", metavar="job")
    setup.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "run":
        return min(run_job(args.job), 1)
    jobs = args.jobs or [DEFAULT_JOB]
    unknown = sorted(set(jobs) - SCHEDULES.keys())
    if unknown:
        parser.error(f"unknown job(s): {', '.join(unknown)}")
    try:
        install(jobs, dry_run=args.dry_run)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"no se pudo instalar: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
