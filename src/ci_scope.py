"""Scope CI Stop-hook paths to the current session (pure helpers, no model calls).

Tracked modified files always count as this session's. An untracked file is
foreign only when this session registered itself and never wrote that file.
Any missing or unreadable state fails closed: everything stays own (blocking).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

_SAFE_ID = re.compile(r"[A-Za-z0-9_.-]+")


def _norm(path: str) -> str:
    return path.replace("\\", "/")


def _state_file(state_dir: Path, session_id: str) -> Path | None:
    if (
        not session_id
        or session_id in {".", ".."}
        or not _SAFE_ID.fullmatch(session_id)
    ):
        return None
    return state_dir / "ci-sessions" / f"{session_id}.json"


def _load(state_dir: Path, session_id: str) -> dict | None:
    file = _state_file(state_dir, session_id)
    if file is None:
        return None
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save(state_dir: Path, session_id: str, data: dict) -> None:
    file = _state_file(state_dir, session_id)
    if file is None:
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(data), encoding="utf-8")


def read_session_start(state_dir: Path, session_id: str) -> float | None:
    start = (_load(state_dir, session_id) or {}).get("start")
    if isinstance(start, bool) or not isinstance(start, (int, float)):
        return None
    return float(start)


def write_session_start(state_dir: Path, session_id: str, ts: float) -> None:
    data = _load(state_dir, session_id) or {}
    data["start"] = ts
    _save(state_dir, session_id, data)


def _touched_file(state_dir: Path, session_id: str) -> Path | None:
    file = _state_file(state_dir, session_id)
    return None if file is None else file.with_suffix(".touched")


def record_touched(state_dir: Path, session_id: str, path: str) -> None:
    """Append one JSON-encoded path per line; appends do not lose concurrent writes."""
    file = _touched_file(state_dir, session_id)
    if file is None:
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_norm(path)) + "\n")


def touched_paths(state_dir: Path, session_id: str) -> set[str] | None:
    file = _touched_file(state_dir, session_id)
    if file is None:
        return set()
    try:
        lines = file.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return set()
    except OSError:
        return None
    touched: set[str] = set()
    for line in lines:
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, str):
            touched.add(_norm(value))
    return touched


def _is_untracked(root: Path, path: str) -> bool:
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "ls-files", "--error-unmatch", "--", path],
            cwd=root,
            capture_output=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 1


def split_scope(
    root: Path,
    paths: list[str],
    session_start: float | None,
    *,
    touched: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Return (own, foreign). `touched` is touched_paths() for this session."""
    if session_start is None or touched is None:
        return list(paths), []
    folded = {os.path.normcase(p) for p in touched}
    own: list[str] = []
    foreign: list[str] = []
    for path in paths:
        rel = _norm(path)
        absolute = (root / path).resolve().as_posix()
        if (
            os.path.normcase(rel) in folded
            or os.path.normcase(absolute) in folded
            or not _is_untracked(root, path)
        ):
            own.append(path)
        else:
            foreign.append(path)
    return own, foreign


def format_foreign_note(foreign: list[str]) -> str:
    if not foreign:
        return ""
    return "Archivos ajenos (otra sesión, no tocados, no bloquean): " + ", ".join(
        foreign
    )
