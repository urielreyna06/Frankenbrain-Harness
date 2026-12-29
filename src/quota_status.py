"""Live quota status across Claude, Codex, Muse and local Antigravity (agy).

Read-only. Orca rate limits come from ``orca account list --json``; only
sanitized metrics are kept (never email, subject or account ids).
Antigravity has no documented quota API for consumer OAuth, so only local
transcript activity is estimated; no private endpoints are probed.

Antigravity % quota, routes investigated (2026-12-01) and rejected:
- Orca 1.4.285 ``rateLimits`` has no antigravity entry (login validation only).
- Local language-server route (used by the open-source extensions
  wusimpl/AntigravityQuotaWatcher and jlcodes99/vscode-antigravity-cockpit):
  find the IDE's language_server process, read its port and CSRF token from the
  process command line, and call its local RPC. That means extracting a
  per-process credential from another process and relying on an undocumented
  internal API; the extension's own README reports it changed and left quota
  stuck at 100%. Fails the "no credential extraction" and "degrade safely"
  requirements, so it is not implemented.
- Cloud Code ``fetchAvailableModels`` (``quotaInfo.remainingFraction``): needs
  the IDE's Google OAuth token, i.e. reusing a consumer token outside the
  product, which is fragile and risks the account; not implemented.
Hence only the local transcript estimate is kept.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

AGENTS = ("claude", "codex", "muse")
HIGH_USAGE_PCT = 85
BLOCKED_PCT = 100
AGY_NOTE = (
    "Orca 1.4.285 does not report Antigravity quota and the only other routes "
    "(IDE language-server token, Cloud Code OAuth) are not used; the counts "
    "shown are a local estimate. Check the Antigravity IDE for the server-side %."
)
NO_DATA_NOTE = "sin uso en esta ventana; aparece tras el primer uso"
NO_DATA_RE = re.compile(
    r"usage-unavailable|usage-not-reported|server_sent_no_usage", re.IGNORECASE
)
QUOTA_ERROR_RE = re.compile(r"rate_limit|quota_exceeded", re.IGNORECASE)

Runner = Callable[[list[str]], tuple[int, str]]


def _default_runner(argv: list[str]) -> tuple[int, str]:
    proc = subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", timeout=60
    )
    return proc.returncode, proc.stdout


def _orca_command() -> str | None:
    configured = os.environ.get("ORCA_CLI_COMMAND")
    if configured:
        return shutil.which(configured) or configured
    return shutil.which("orca")


def _fmt_reset(window: dict[str, Any]) -> str | None:
    desc = window.get("resetDescription")
    if desc:
        return str(desc)
    ms = window.get("resetsAt")
    if isinstance(ms, (int, float)):
        return datetime.fromtimestamp(ms / 1000).strftime("%Y-%m-%d %H:%M")
    return None


def classify(session_pct: Any, weekly_pct: Any, status: str) -> str:
    """AVAILABLE (<85%), HIGH_USAGE (85..99%), BLOCKED (>=100% or error)."""
    if status != "ok":
        return "BLOCKED"
    if not isinstance(session_pct, (int, float)) or not isinstance(
        weekly_pct, (int, float)
    ):
        return "BLOCKED"
    peak = max(session_pct, weekly_pct)
    if peak >= BLOCKED_PCT:
        return "BLOCKED"
    if peak >= HIGH_USAGE_PCT:
        return "HIGH_USAGE"
    return "AVAILABLE"


def _is_no_data(entry: dict[str, Any]) -> bool:
    """Provider says it has no usage data yet (not an auth/limit failure)."""
    meta = entry.get("usageMetadata")
    kind = meta.get("failureKind") if isinstance(meta, dict) else None
    return isinstance(kind, str) and bool(NO_DATA_RE.search(kind))


def _blocked(agent: str, reason: str) -> dict[str, Any]:
    return {
        "agent": agent,
        "plan": None,
        "session_pct": None,
        "session_reset": None,
        "weekly_pct": None,
        "weekly_reset": None,
        "status": "BLOCKED",
        "source_status": reason,
    }


def collect_orca_quotas(runner: Runner | None = None) -> list[dict[str, Any]]:
    """Return sanitized quota rows for claude, codex and muse."""
    if runner is None:
        cmd = _orca_command()
        if cmd is None:
            return [_blocked(a, "orca-cli-not-found") for a in AGENTS]
        argv = [cmd, "account", "list", "--json"]
        runner = _default_runner
    else:
        argv = ["orca", "account", "list", "--json"]
    try:
        code, out = runner(argv)
    except (OSError, subprocess.SubprocessError):
        return [_blocked(a, "orca-cli-failed") for a in AGENTS]
    if code != 0:
        return [_blocked(a, "orca-cli-failed") for a in AGENTS]
    try:
        payload = json.loads(out)
    except (json.JSONDecodeError, TypeError):
        return [_blocked(a, "orca-json-invalid") for a in AGENTS]
    limits: dict[str, Any] = {}
    if isinstance(payload, dict):
        result = payload.get("result")
        if isinstance(result, dict) and isinstance(result.get("rateLimits"), dict):
            limits = result["rateLimits"]
    rows = []
    for agent in AGENTS:
        entry = limits.get(agent)
        if not isinstance(entry, dict):
            rows.append(_blocked(agent, "missing"))
            continue
        if _is_no_data(entry):
            rows.append(
                {
                    "agent": agent,
                    "plan": entry.get("planType"),
                    "session_pct": None,
                    "session_reset": None,
                    "weekly_pct": None,
                    "weekly_reset": None,
                    "status": "NO_DATA",
                    "source_status": "usage-unavailable",
                    "note": NO_DATA_NOTE,
                }
            )
            continue
        session = entry.get("session")
        session = session if isinstance(session, dict) else {}
        weekly = entry.get("weekly")
        weekly = weekly if isinstance(weekly, dict) else {}
        source_status = "error" if entry.get("error") else str(entry.get("status"))
        session_pct = session.get("usedPercent")
        weekly_pct = weekly.get("usedPercent")
        rows.append(
            {
                "agent": agent,
                "plan": entry.get("planType"),
                "session_pct": session_pct,
                "session_reset": _fmt_reset(session),
                "weekly_pct": weekly_pct,
                "weekly_reset": _fmt_reset(weekly),
                "status": classify(session_pct, weekly_pct, source_status),
                "source_status": source_status,
            }
        )
    return rows


def _line_date(obj: Any, fallback: date) -> date:
    if isinstance(obj, dict) and isinstance(obj.get("created_at"), str):
        try:
            parsed = datetime.fromisoformat(obj["created_at"].replace("Z", "+00:00"))
        except ValueError:
            return fallback
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone()
        return parsed.date()
    return fallback


def collect_agy_local_usage(
    brain_dir: Path | None = None, today: date | None = None
) -> dict[str, Any]:
    """Estimate local agy activity from transcripts (read-only, local date)."""
    if brain_dir is None:
        home = Path(os.environ.get("USERPROFILE") or Path.home())
        brain_dir = home / ".gemini" / "antigravity-cli" / "brain"
    today = today or date.today()
    week_start = today - timedelta(days=6)
    usage: dict[str, Any] = {
        "brain_dir_found": brain_dir.is_dir(),
        "conversations_today": 0,
        "conversations_7d": 0,
        "turns_today": 0,
        "bytes_today": 0,
        "est_tokens_today": 0,
        "quota_errors_today": 0,
        "provider_pct_exposed": False,
        "note": AGY_NOTE,
    }
    if not usage["brain_dir_found"]:
        return usage
    pattern = "*/.system_generated/logs/transcript.jsonl"
    for transcript in sorted(brain_dir.glob(pattern)):
        try:
            fallback = date.fromtimestamp(transcript.stat().st_mtime)
            raw_lines = transcript.read_bytes().splitlines()
        except OSError:
            continue
        seen_today = seen_week = False
        for raw in raw_lines:
            if not raw.strip():
                continue
            text = raw.decode("utf-8", errors="replace")
            try:
                obj = json.loads(text)
            except json.JSONDecodeError:
                obj = None
            day = _line_date(obj, fallback)
            if week_start <= day <= today:
                seen_week = True
            if day != today:
                continue
            seen_today = True
            usage["bytes_today"] += len(raw)
            if isinstance(obj, dict) and obj.get("type") == "USER_INPUT":
                usage["turns_today"] += 1
            if QUOTA_ERROR_RE.search(text):
                usage["quota_errors_today"] += 1
        usage["conversations_today"] += int(seen_today)
        usage["conversations_7d"] += int(seen_week)
    usage["est_tokens_today"] = usage["bytes_today"] // 4
    return usage


def recommend_order(agents: list[dict[str, Any]]) -> list[str]:
    """Non-blocked agents, lowest weekly usage first; NO_DATA agents last."""
    usable = [a for a in agents if a["status"] != "BLOCKED"]
    usable.sort(
        key=lambda a: (
            a["status"] == "NO_DATA",
            a["weekly_pct"] or 0,
            a["session_pct"] or 0,
            a["agent"],
        )
    )
    return [a["agent"] for a in usable]


def compute_width(
    cpu_count: int | None,
    available_mem_bytes: int | None,
    agents: list[dict[str, Any]],
    *,
    cpus_per_worker: int = 2,
    mem_per_worker_bytes: int = 2 * 1024**3,
) -> dict[str, int | None]:
    """``width = min(resource_width, quota_width)``: parallel workers to launch.

    Pure. ``resource_width`` is bounded by CPUs and free memory (an unknown input
    imposes no bound, but at least one is needed; with none the width is 1).
    ``quota_width`` counts agents that are AVAILABLE or NO_DATA; HIGH_USAGE and
    BLOCKED agents contribute nothing, so exhausted quota yields width 0.
    """
    bounds = []
    if cpu_count is not None:
        bounds.append(cpu_count // cpus_per_worker)
    if available_mem_bytes is not None:
        bounds.append(available_mem_bytes // mem_per_worker_bytes)
    resource = max(1, min(bounds)) if bounds else 1
    quota = sum(1 for a in agents if a["status"] in ("AVAILABLE", "NO_DATA"))
    return {
        "width": min(resource, quota),
        "resource_width": resource,
        "quota_width": quota,
    }


def available_memory_bytes() -> int | None:
    """Free physical memory, or None when it cannot be read (stdlib only)."""
    if os.name == "nt":
        import ctypes

        class _Mem(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("load", ctypes.c_ulong),
                ("total", ctypes.c_ulonglong),
                ("avail", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong),
                ("avail_page", ctypes.c_ulonglong),
                ("total_virt", ctypes.c_ulonglong),
                ("avail_virt", ctypes.c_ulonglong),
                ("avail_ext", ctypes.c_ulonglong),
            ]

        mem = _Mem()
        mem.length = ctypes.sizeof(_Mem)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
            return int(mem.avail)
        return None
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return None


def build_report(
    runner: Runner | None = None,
    brain_dir: Path | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    agents = collect_orca_quotas(runner)
    return {
        "agents": agents,
        "antigravity_local": collect_agy_local_usage(brain_dir, today),
        "recommended_order": recommend_order(agents),
    }


def _pct(value: Any) -> str:
    return f"{value}%" if isinstance(value, (int, float)) else "-"


def render_text(report: dict[str, Any]) -> str:
    header = f"{'AGENT':<7} {'PLAN':<22} {'SESSION':>7} {'WEEKLY':>7}  {'STATUS':<10}"
    lines = [header + " RESETS (session / weekly)"]
    for a in report["agents"]:
        status = a["status"]
        if status == "BLOCKED":
            status += f" ({a['source_status']})"
        elif status == "NO_DATA":
            status = "SIN DATOS"
        lines.append(
            f"{a['agent']:<7} {str(a['plan'] or '-')[:22]:<22} "
            f"{_pct(a['session_pct']):>7} {_pct(a['weekly_pct']):>7}  "
            f"{status:<10} {a['session_reset'] or '-'} / {a['weekly_reset'] or '-'}"
        )
        if a.get("note"):
            lines.append(f"  {a['agent']}: {a['note']}")
    agy = report["antigravity_local"]
    lines.append("")
    if agy["brain_dir_found"]:
        lines.append(
            f"agy (local): conversations today={agy['conversations_today']} "
            f"7d={agy['conversations_7d']} | turns today={agy['turns_today']} | "
            f"bytes today={agy['bytes_today']} (~{agy['est_tokens_today']} tokens)"
            f" | quota errors today={agy['quota_errors_today']}"
        )
    else:
        lines.append("agy (local): no Antigravity brain directory found")
    lines.append(f"  note: {agy['note']}")
    lines.append("")
    order = report["recommended_order"]
    lines.append(
        "Recommended delegation order (lowest weekly first): "
        + (" > ".join(order) if order else "none available")
    )
    if "width" in report:
        w = report["width"]
        lines.append(
            f"Recommended parallel width: {w['width']} "
            f"(resources={w['resource_width']}, quota={w['quota_width']})"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fbk quota", description="Live quota status across agents."
    )
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument(
        "--width",
        action="store_true",
        help="also recommend parallel worker width = min(resources, quota)",
    )
    args = parser.parse_args(argv)
    report = build_report()
    if args.width:
        report["width"] = compute_width(
            os.cpu_count(), available_memory_bytes(), report["agents"]
        )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        print(render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
