"""Best-effort background issue reporting for failures owned by a Stop session."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from src.learning_capture import redact

REPO_ROOT = Path(__file__).resolve().parents[1]
SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_.-]+")
MAX_FAILURE_FILES = 50


def _prune_old_files(directory: Path) -> None:
    try:
        files = sorted(
            (path for path in directory.iterdir() if path.is_file()),
            key=lambda path: path.stat().st_mtime_ns,
            reverse=True,
        )
        for path in files[MAX_FAILURE_FILES:]:
            path.unlink(missing_ok=True)
    except OSError:
        pass


def trigger(
    state_dir: Path,
    session_id: str,
    log_text: str,
    fingerprint: str,
    popen=subprocess.Popen,
) -> str:
    """Launch one report per session and fingerprint; never disturb the hook."""
    if os.environ.get("FBK_CI_SELFHEAL") == "0":
        return ""
    if not isinstance(session_id, str) or session_id in {".", ".."}:
        return ""
    if not SAFE_SESSION_ID.fullmatch(session_id):
        return ""

    marker = None
    try:
        directory = Path(state_dir) / "ci-failures"
        directory.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
        marker = directory / f"{session_id}-{key}.reported"
        try:
            with marker.open("x", encoding="utf-8"):
                pass
        except FileExistsError:
            return ""
        log_file = directory / f"{session_id}-{time.time_ns()}.log"
        log_file.write_text(redact(log_text), encoding="utf-8")
        json_file = log_file.with_suffix(".json")
        options = (
            {"start_new_session": True}
            if os.name != "nt"
            else {
                "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                | subprocess.DETACHED_PROCESS
                | subprocess.CREATE_NO_WINDOW
                | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
            }
        )
        with json_file.open("x", encoding="utf-8") as output:
            argv = [
                sys.executable,
                "-m",
                "src.ci_selfheal",
                "report",
                "--log-file",
                str(log_file),
                "--source",
                "stop",
            ]
            launch_options = {
                "cwd": REPO_ROOT,
                "stdin": subprocess.DEVNULL,
                "stdout": output,
                "stderr": subprocess.DEVNULL,
                "close_fds": True,
                **options,
            }
            try:
                popen(argv, **launch_options)
            except OSError:
                breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
                if not breakaway or os.name != "nt":
                    raise
                popen(
                    argv,
                    **{
                        **launch_options,
                        "creationflags": options["creationflags"] & ~breakaway,
                    },
                )
        _prune_old_files(directory)
        return f"Issue: se está abriendo (ver {json_file})"
    except Exception:
        if marker is not None:
            try:
                marker.unlink(missing_ok=True)
            except OSError:
                pass
        return ""
