"""Read-only Windows PC health snapshot and stale-file review flags."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

GIB = 1024**3
MIB = 1024**2
DAY_SECONDS = 86400
OLLAMA_URL = "http://127.0.0.1:11434/api/generate"


def _default_drives():
    return [
        Path(f"{letter}:\\") for letter in ("C", "A") if Path(f"{letter}:\\").exists()
    ]


def _default_caches():
    local = os.environ.get("LOCALAPPDATA")
    profile = os.environ.get("USERPROFILE")
    candidates = [os.environ.get("TEMP")]
    if local:
        candidates.extend([Path(local) / "npm-cache", Path(local) / "pip" / "cache"])
    if profile:
        candidates.append(Path(profile) / ".cache")
    return [Path(path) for path in candidates if path]


def _default_stale_roots():
    profile = os.environ.get("USERPROFILE")
    return [Path(profile) / name for name in ("Downloads", "Desktop") if profile]


def collect_disk_usage(drives=None, disk_usage=shutil.disk_usage):
    """Return available disk counters without changing any drive."""
    result = []
    for drive in _default_drives() if drives is None else drives:
        path = Path(drive)
        if not path.exists():
            continue
        try:
            usage = disk_usage(path)
        except OSError:
            continue
        label = path.drive or path.name
        result.append(
            {
                "drive": label.rstrip("\\/"),
                "total_bytes": usage.total,
                "used_bytes": usage.used,
                "free_bytes": usage.free,
            }
        )
    return result


def collect_memory_processes(runner=subprocess.run, *, is_windows=None):
    """Read CIM memory and process counters; return empty counters on failure."""
    if is_windows is None:
        is_windows = os.name == "nt"
    if not is_windows:
        return {
            "total_bytes": None,
            "free_bytes": None,
            "used_bytes": None,
            "top_processes": [],
        }
    script = (
        "$m=Get-CimInstance Win32_OperatingSystem; "
        "$p=Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 12 Name,Id,WorkingSet64; "
        "@{total_bytes=[int64]$m.TotalVisibleMemorySize*1024; "
        "free_bytes=[int64]$m.FreePhysicalMemory*1024; "
        "top_processes=@($p | ForEach-Object { @{name=$_.Name; pid=$_.Id; working_set_bytes=$_.WorkingSet64} })} "
        "| ConvertTo-Json -Depth 5 -Compress"
    )
    try:
        completed = runner(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        data = json.loads(completed.stdout)
        total = int(data["total_bytes"])
        free = int(data["free_bytes"])
        processes = [
            {
                "name": str(item["name"]),
                "pid": int(item["pid"]),
                "working_set_bytes": int(item["working_set_bytes"]),
            }
            for item in data.get("top_processes", [])
        ]
        return {
            "total_bytes": total,
            "free_bytes": free,
            "used_bytes": total - free,
            "top_processes": processes,
        }
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {
            "total_bytes": None,
            "free_bytes": None,
            "used_bytes": None,
            "top_processes": [],
        }


def _walk_files(root, max_depth=None):
    """Yield regular files without following directory symlinks."""
    stack = [(Path(root), 0)]
    while stack:
        directory, depth = stack.pop()
        try:
            with os.scandir(directory) as entries:
                children = sorted(entries, key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in children:
            try:
                if entry.is_file(follow_symlinks=False):
                    yield Path(entry.path), entry.stat(follow_symlinks=False), depth
                elif entry.is_dir(follow_symlinks=False) and (
                    max_depth is None or depth < max_depth
                ):
                    stack.append((Path(entry.path), depth + 1))
            except OSError:
                continue


def collect_cache_sizes(cache_dirs=None):
    """Count enumerable cache files and bytes; sizes do not imply safe cleanup."""
    directories = []
    for index, path in enumerate(
        _default_caches() if cache_dirs is None else cache_dirs, 1
    ):
        files = 0
        size = 0
        for _, stat, _ in _walk_files(path):
            files += 1
            size += stat.st_size
        directories.append({"label": f"Caché {index}", "files": files, "bytes": size})
    return {
        "directories": directories,
        "total_files": sum(item["files"] for item in directories),
        "total_bytes": sum(item["bytes"] for item in directories),
    }


def scan_stale_files(
    roots, *, days_warn=60, days_old=90, max_depth=2, top_n=15, now=None
):
    """Flag old files using category labels, never their names or absolute paths."""
    if days_warn < 0 or days_old < days_warn or max_depth < 0 or top_n < 0:
        raise ValueError("Los umbrales, profundidad y límite deben ser válidos")
    current = time.time() if now is None else now
    scanned = warn_count = old_count = warn_bytes = old_bytes = 0
    candidates = []
    for index, root in enumerate(roots, 1):
        for path, stat, _ in _walk_files(root, max_depth=max_depth):
            scanned += 1
            age_days = max(0, int((current - stat.st_mtime) // DAY_SECONDS))
            if age_days <= days_warn:
                continue
            warn_count += 1
            warn_bytes += stat.st_size
            is_old = age_days > days_old
            if is_old:
                old_count += 1
                old_bytes += stat.st_size
            suffix = path.suffix.lower()
            category = (
                suffix
                if suffix
                and suffix.isascii()
                and suffix[1:].isalnum()
                and len(suffix) <= 12
                else "sin extensión"
            )
            candidates.append(
                {
                    "label": f"Raíz {index} / {category}",
                    "age_days": age_days,
                    "size_bytes": stat.st_size,
                    "flag": f">{days_old if is_old else days_warn} d",
                }
            )
    candidates.sort(
        key=lambda item: (-item["size_bytes"], -item["age_days"], item["label"])
    )
    return {
        "scanned_files": scanned,
        "warn_count": warn_count,
        "warn_bytes": warn_bytes,
        "old_count": old_count,
        "old_bytes": old_bytes,
        "top_files": candidates[:top_n],
    }


def build_report(
    *,
    drives=None,
    cache_dirs=None,
    stale_roots=None,
    days_warn=60,
    days_old=90,
    memory_runner=subprocess.run,
    now=None,
):
    roots = _default_stale_roots() if stale_roots is None else stale_roots
    return {
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "disks": collect_disk_usage(drives),
        "memory": collect_memory_processes(memory_runner),
        "caches": collect_cache_sizes(cache_dirs),
        "stale_files": scan_stale_files(
            roots, days_warn=days_warn, days_old=days_old, now=now
        ),
        "thresholds": {"days_warn": days_warn, "days_old": days_old},
        "summary_status": "deterministic",
    }


def alert_exit_code(report):
    memory_free = report.get("memory", {}).get("free_bytes")
    if memory_free is not None and memory_free < 4 * GIB:
        return 0
    if any(
        str(disk.get("drive", "")).upper() == "C:"
        and disk.get("free_bytes", 0) < 25 * GIB
        for disk in report.get("disks", [])
    ):
        return 0
    if report.get("stale_files", {}).get("warn_bytes", 0) > 200 * MIB:
        return 0
    return 2


def _aggregate_for_model(report):
    """Whitelist only numeric counters and fixed drive labels for local inference."""
    return {
        "disks": [
            {
                "drive": (
                    disk["drive"] if disk.get("drive") in ("C:", "A:") else "other"
                ),
                "free_bytes": disk.get("free_bytes"),
                "total_bytes": disk.get("total_bytes"),
            }
            for disk in report.get("disks", [])
        ],
        "memory": {
            key: report.get("memory", {}).get(key)
            for key in ("total_bytes", "free_bytes", "used_bytes")
        },
        "caches": {
            key: report.get("caches", {}).get(key)
            for key in ("total_files", "total_bytes")
        },
        "stale_files": {
            key: report.get("stale_files", {}).get(key)
            for key in (
                "scanned_files",
                "warn_count",
                "warn_bytes",
                "old_count",
                "old_bytes",
            )
        },
    }


def summarize_report(report, *, model="qwen3:1.7b"):
    """Ask local Ollama for a short summary; failures retain deterministic data."""
    payload = {
        "model": model,
        "stream": False,
        "options": {"num_ctx": 2048},
        "prompt": "Resume brevemente en español estas métricas agregadas. No sugieras acciones automáticas:\n"
        + json.dumps(_aggregate_for_model(report), ensure_ascii=False),
    }
    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            answer = json.load(response)
        summary = str(answer["response"]).strip()
        if not summary:
            raise ValueError("Empty Ollama response")
        return {**report, "summary_status": "ollama", "summary": summary}
    except (OSError, TimeoutError, ValueError, KeyError, TypeError):
        return {**report, "summary_status": "fallback_deterministic"}


def _gib(value):
    return "n/d" if value is None else f"{value / GIB:.2f}"


def _mib(value):
    return f"{value / MIB:.2f}"


def render_markdown(report):
    """Render a Spanish report with review flags and no identifying filenames."""
    memory = report.get("memory", {})
    caches = report.get("caches", {})
    stale = report.get("stale_files", {})
    thresholds = report.get("thresholds", {})
    days_warn = thresholds.get("days_warn", 60)
    days_old = thresholds.get("days_old", 90)
    lines = [
        "# Auditoría de salud del PC",
        "",
        "Modo solo reporte: ningún archivo fue eliminado",
        "",
        "## Discos",
        "",
        "| Unidad | Total GiB | Usado GiB | Libre GiB |",
        "|---|---:|---:|---:|",
    ]
    lines.extend(
        f"| {disk['drive']} | {_gib(disk['total_bytes'])} | {_gib(disk['used_bytes'])} | {_gib(disk['free_bytes'])} |"
        for disk in report.get("disks", [])
    )
    lines.extend(
        [
            "",
            "## Memoria",
            "",
            "| Total GiB | Usada GiB | Libre GiB |",
            "|---:|---:|---:|",
            f"| {_gib(memory.get('total_bytes'))} | {_gib(memory.get('used_bytes'))} | {_gib(memory.get('free_bytes'))} |",
            "",
            "## Procesos por memoria residente",
            "",
            "| Proceso | PID | Memoria MiB |",
            "|---|---:|---:|",
        ]
    )
    lines.extend(
        f"| {str(item['name']).replace('|', '/')} | {item['pid']} | {_mib(item['working_set_bytes'])} |"
        for item in memory.get("top_processes", [])
    )
    lines.extend(
        [
            "",
            "## Cachés medidas, sin limpiar",
            "",
            "| Caché | Archivos | MiB |",
            "|---|---:|---:|",
        ]
    )
    lines.extend(
        f"| {item['label']} | {item['files']} | {_mib(item['bytes'])} |"
        for item in caches.get("directories", [])
    )
    lines.extend(
        [
            f"| Total | {caches.get('total_files', 0)} | {_mib(caches.get('total_bytes', 0))} |",
            "",
            "## Archivos antiguos para revisión",
            "",
            f"Los archivos de más de {days_old} días están incluidos en los de más de {days_warn} días; no se suman.",
            "",
            f"| Examinados | >{days_warn} d: archivos | >{days_warn} d: MiB | >{days_old} d: archivos | >{days_old} d: MiB |",
            "|---:|---:|---:|---:|---:|",
            f"| {stale.get('scanned_files', 0)} | {stale.get('warn_count', 0)} | {_mib(stale.get('warn_bytes', 0))} | {stale.get('old_count', 0)} | {_mib(stale.get('old_bytes', 0))} |",
            "",
            "| Archivo o categoría | MiB | Antigüedad días | Bandera |",
            "|---|---:|---:|---|",
        ]
    )
    lines.extend(
        f"| {item['label']} | {_mib(item['size_bytes'])} | {item['age_days']} | {item['flag']} |"
        for item in stale.get("top_files", [])
    )
    lines.extend(
        ["", f"Estado del resumen: {report.get('summary_status', 'deterministic')}."]
    )
    if report.get("summary"):
        lines.extend(["", "## Resumen local", "", report["summary"]])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emitir JSON en stdout")
    parser.add_argument(
        "--out", type=Path, help="Escribir informe Markdown en esta ruta"
    )
    parser.add_argument("--days-warn", type=int, default=60)
    parser.add_argument("--days-old", type=int, default=90)
    parser.add_argument("--summarize", action="store_true")
    parser.add_argument("--model", default="qwen3:1.7b")
    parser.add_argument("--check-alerts", action="store_true")
    args = parser.parse_args(argv)
    if args.days_warn < 0 or args.days_old < args.days_warn:
        parser.error(
            "--days-old debe ser mayor o igual que --days-warn y ambos no negativos"
        )
    report = build_report(days_warn=args.days_warn, days_old=args.days_old)
    if args.summarize:
        report = summarize_report(report, model=args.model)
    if args.out:
        args.out.write_text(render_markdown(report), encoding="utf-8")
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif not args.out and not args.check_alerts:
        print(render_markdown(report), end="")
    return alert_exit_code(report) if args.check_alerts else 0


if __name__ == "__main__":
    sys.exit(main())
