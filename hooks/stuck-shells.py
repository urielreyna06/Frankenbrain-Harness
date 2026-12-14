#!/usr/bin/env python3
"""Report (never kill) old background shell wait loops at UserPromptSubmit."""

import datetime
import json
import os
import re
import subprocess
import time

THRESHOLD_S = int(os.environ.get("STUCK_SHELL_MINUTES", "30")) * 60
LOOP = re.compile(r"\b(until|while)\b.*\bdo\b.*\bsleep\b", re.S)
POWERSHELL_LOOP = re.compile(r"\bwhile\s*\(.*?\).*?\{.*?\bStart-Sleep\b", re.I | re.S)
SNAPSHOT = re.compile(r"shell-snapshots/snapshot-bash-\d+-(\w+)\.sh")
EVAL = re.compile(r"eval '(.*?)' < /dev/null", re.S)
PGREP_F = re.compile(r'pgrep\s+-[a-zA-Z]*f[a-zA-Z]*\s+"([^"]+)"')
WINDOWS_JSON_DATE = re.compile(r"^/Date\((-?\d+)(?:[+-]\d{4})?\)/$")
CIM_COMMAND = (
    "Get-CimInstance Win32_Process | "
    "Select-Object ProcessId,CreationDate,CommandLine | ConvertTo-Json -Compress"
)


def boot_time() -> float:
    with open("/proc/stat") as source:
        for line in source:
            if line.startswith("btime"):
                return float(line.split()[1])
    return 0.0


def iter_linux_processes():
    """Keep the original /proc timing and command-line reading on Linux."""
    hz = os.sysconf("SC_CLK_TCK")
    btime = boot_time()
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as source:
                cmd = source.read().replace(b"\0", b" ").decode(errors="replace")
            if "shell-snapshots/snapshot-bash" not in cmd:
                continue
            with open(f"/proc/{pid}/stat") as source:
                start_ticks = int(source.read().rsplit(")", 1)[1].split()[19])
            yield int(pid), btime + start_ticks / hz, cmd
        except (OSError, ValueError, IndexError):
            continue


def _windows_powershell() -> str:
    sysroot = os.environ.get("SystemRoot") or r"C:\Windows"
    candidate = os.path.join(
        sysroot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )
    return candidate if os.path.isfile(candidate) else "powershell"


def iter_windows_processes():
    """Query CIM without invoking a shell; failure leaves the hook quiet."""
    try:
        result = subprocess.run(
            [_windows_powershell(), "-NoProfile", "-Command", CIM_COMMAND],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        records = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return
    if isinstance(records, dict):
        records = [records]
    if not isinstance(records, list):
        return
    for record in records:
        try:
            cmd = record["CommandLine"]
            if not isinstance(cmd, str):
                continue
            date_text = record["CreationDate"]
            date_match = WINDOWS_JSON_DATE.fullmatch(date_text)
            if date_match:
                started = int(date_match.group(1)) / 1000
            else:
                created = datetime.datetime.fromisoformat(date_text)
                if created.tzinfo is None:
                    created = created.astimezone()
                started = created.timestamp()
            yield int(record["ProcessId"]), started, cmd
        except (KeyError, TypeError, ValueError, OverflowError):
            continue


def iter_processes():
    if os.name == "nt":
        yield from iter_windows_processes()
    else:
        yield from iter_linux_processes()


def find_stuck_shells(processes, now, threshold_s):
    found = []
    for pid, started, cmd in processes:
        bash = "shell-snapshots/snapshot-bash" in cmd
        body_match = EVAL.search(cmd) if bash else None
        body = body_match.group(1) if body_match else cmd
        if not (
            (bash and LOOP.search(body)) or (not bash and POWERSHELL_LOOP.search(body))
        ):
            continue
        age = now - started
        if age < threshold_s:
            continue
        snap = SNAPSHOT.search(cmd)
        reason = ""
        match = PGREP_F.search(body)
        if match and match.group(1) in cmd:
            reason = " [pgrep -f matches its own command line: never ends]"
        found.append(
            f"- PID {pid}, {int(age // 60)} min, session snapshot "
            f"{snap.group(1) if snap else '?'}{reason}: {body.strip()[:160]}"
        )
    return found


def main() -> None:
    found = find_stuck_shells(iter_processes(), time.time(), THRESHOLD_S)
    if not found:
        return
    message = (
        "Stuck-shell check (report only): background wait-loops older than "
        f"{THRESHOLD_S // 60} min found. Verify each (does the awaited file/process "
        "still exist?) and kill only provably stuck ones by PID; never kill another "
        "session's active wait.\n" + "\n".join(found)
    )
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": message,
                }
            }
        )
    )


if __name__ == "__main__":
    main()
