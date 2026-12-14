"""Read-only PC health reporting contracts."""

import json
import os
import time
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

from src import pc_health_audit as audit


def test_disk_and_windows_memory_collectors_are_injectable(tmp_path):
    usage = namedtuple("Usage", "total used free")(100, 60, 40)
    disks = audit.collect_disk_usage([tmp_path], disk_usage=lambda _: usage)
    assert disks[0]["free_bytes"] == 40

    class Completed:
        stdout = json.dumps(
            {
                "total_bytes": 100,
                "free_bytes": 40,
                "top_processes": [
                    {"name": "example", "pid": 123, "working_set_bytes": 50}
                ],
            }
        )

    memory = audit.collect_memory_processes(
        runner=lambda *args, **kwargs: Completed(), is_windows=True
    )
    assert memory["used_bytes"] == 60
    assert memory["top_processes"][0]["pid"] == 123


def test_stale_files_depth_age_privacy_and_no_deletion(tmp_path):
    root = tmp_path / "private-user" / "Downloads"
    nested = root / "folder"
    too_deep = nested / "deeper"
    too_deep.mkdir(parents=True)
    now = time.time()
    files = {
        "fresh secret.txt": (root, 10),
        "warn secret.pdf": (root, 65),
        "old secret.zip": (nested, 95),
        "hidden secret.docx": (too_deep, 100),
    }
    for name, (parent, age) in files.items():
        path = parent / name
        path.write_bytes(b"data")
        os.utime(path, (now - age * 86400, now - age * 86400))

    result = audit.scan_stale_files([root], max_depth=1, now=now)

    assert result["scanned_files"] == 3
    assert result["warn_count"] == 2
    assert result["old_count"] == 1
    assert result["warn_bytes"] == 8
    assert result["old_bytes"] == 4
    serialized = json.dumps(result)
    assert "private-user" not in serialized
    assert "secret" not in serialized
    assert all(
        path.exists()
        for parent, _ in files.values()
        for path in parent.glob("* secret.*")
    )


def test_cache_sizes_aggregate_and_ignore_missing(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "a").write_bytes(b"123")
    (first / "child").mkdir()
    (first / "child" / "b").write_bytes(b"12")
    (second / "c").write_bytes(b"1")

    result = audit.collect_cache_sizes([first, second, tmp_path / "absent"])

    assert result["total_bytes"] == 6
    assert result["total_files"] == 3
    assert result["directories"][0]["bytes"] == 5
    assert result["directories"][2]["files"] == 0
    assert str(tmp_path) not in json.dumps(result)


def test_alert_exit_codes():
    healthy = {
        "memory": {"free_bytes": 5 * audit.GIB},
        "disks": [{"drive": "C:", "free_bytes": 30 * audit.GIB}],
        "stale_files": {"warn_bytes": 0},
    }
    assert audit.alert_exit_code(healthy) == 2
    for changed in (
        {"memory": {"free_bytes": 3 * audit.GIB}},
        {"disks": [{"drive": "C:", "free_bytes": 20 * audit.GIB}]},
        {"stale_files": {"warn_bytes": 201 * audit.MIB}},
    ):
        report = {**healthy, **changed}
        assert audit.alert_exit_code(report) == 0


def test_markdown_has_tables_flags_and_notice():
    report = {
        "disks": [
            {
                "drive": "C:",
                "total_bytes": 100 * audit.GIB,
                "used_bytes": 70 * audit.GIB,
                "free_bytes": 30 * audit.GIB,
            }
        ],
        "memory": {
            "total_bytes": 16 * audit.GIB,
            "free_bytes": 5 * audit.GIB,
            "used_bytes": 11 * audit.GIB,
            "top_processes": [],
        },
        "caches": {"directories": [], "total_files": 0, "total_bytes": 0},
        "stale_files": {
            "scanned_files": 1,
            "warn_count": 1,
            "warn_bytes": 10,
            "old_count": 0,
            "old_bytes": 0,
            "top_files": [
                {
                    "label": "Raíz 1 / .pdf",
                    "age_days": 65,
                    "size_bytes": 10,
                    "flag": ">60 d",
                }
            ],
        },
        "summary_status": "deterministic",
    }
    rendered = audit.render_markdown(report)
    assert "| Unidad |" in rendered
    assert "| Caché |" in rendered
    assert "| Archivo o categoría |" in rendered
    assert ">60 d" in rendered
    assert "Modo solo reporte: ningún archivo fue eliminado" in rendered
    custom = audit.render_markdown(
        {**report, "thresholds": {"days_warn": 30, "days_old": 45}}
    )
    assert ">30 d: archivos" in custom
    assert ">45 d: archivos" in custom


def test_ollama_offline_falls_back_without_raw_names():
    report = {
        "disks": [],
        "memory": {},
        "caches": {"total_bytes": 0, "total_files": 0},
        "stale_files": {
            "warn_count": 0,
            "warn_bytes": 0,
            "old_count": 0,
            "old_bytes": 0,
            "top_files": [{"label": "secret.txt"}],
        },
    }
    with patch.object(
        audit.urllib.request, "urlopen", side_effect=OSError("offline")
    ) as urlopen:
        result = audit.summarize_report(report)
    assert result["summary_status"] == "fallback_deterministic"
    payload = json.loads(urlopen.call_args.args[0].data)
    assert "secret.txt" not in payload["prompt"]
    assert payload["options"]["num_ctx"] == 2048
    assert urlopen.call_args.kwargs["timeout"] == 30
