"""Collect recent, redacted learning signals without changing their sources."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_SIGNALS = 50
MAX_SNIPPET = 300
_SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[^\n]*"
    r"|(?:ghp_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]+"
    r"|AIza[A-Za-z0-9_-]+|xoxb-[A-Za-z0-9-]+"
    r"|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)",
    re.DOTALL,
)
_HEADINGS = {"what should not be repeated", "remaining"}


def snippet(value: str) -> str:
    """Remove secrets before enforcing the output limit."""
    return _SECRETS.sub("[REDACTED]", value).strip()[:MAX_SNIPPET]


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value, timezone.utc)
        except (OverflowError, ValueError, OSError):
            return None
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(filter(None, (_text(part) for part in value)))
    if isinstance(value, dict):
        for key in ("text", "content", "message", "payload", "event", "type"):
            if key in value:
                found = _text(value[key])
                if found:
                    return found
        return json.dumps(value, ensure_ascii=False)
    return ""


def _signal(source: str, stamp: datetime, path: Path, value: str) -> dict[str, str]:
    return {
        "source": source,
        "timestamp": _iso(stamp),
        "path": str(path),
        "snippet": snippet(value),
    }


def _collect_jsonl(
    root: Path,
    pattern: str,
    source: str,
    watermark: datetime | None,
    file_cursors: dict[str, dict[str, int]],
    limit: int | None = None,
) -> tuple[list[dict[str, str]], dict[str, dict[str, int]]]:
    """Read new JSONL bytes and return updated per-file cursors."""
    if not root.is_dir():
        return [], file_cursors
    found = []
    updated = file_cursors
    for path in sorted(root.glob(pattern)):
        if not path.is_file():
            continue
        try:
            stat = path.stat()
            key = path.resolve().as_posix()
            previous = file_cursors.get(key, {})
            old_offset = previous.get("offset", 0)
            old_mtime = previous.get("mtime_ns")
            if not isinstance(old_offset, int) or old_offset < 0:
                old_offset = 0
            if old_mtime == stat.st_mtime_ns and old_offset == stat.st_size:
                continue
            offset = old_offset if stat.st_size > old_offset else 0
            fallback = datetime.fromtimestamp(stat.st_mtime, timezone.utc)
            with path.open("rb") as stream:
                stream.seek(offset)
                for line in stream:
                    try:
                        record = json.loads(line.decode("utf-8", errors="replace"))
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(record, dict):
                        continue
                    stamp = next(
                        (
                            parsed
                            for key in ("timestamp", "time", "ts", "created_at")
                            if (parsed := _timestamp(record.get(key))) is not None
                        ),
                        fallback,
                    )
                    if watermark is None or stamp > watermark:
                        found.append(_signal(source, stamp, path, _text(record)))
                        if limit is not None and len(found) >= limit:
                            return found, updated
                updated = {
                    **updated,
                    key: {"mtime_ns": stat.st_mtime_ns, "offset": stream.tell()},
                }
        except OSError:
            continue
    return found, updated


def collect_jsonl(
    root: Path, pattern: str, source: str, watermark: datetime | None
) -> list[dict[str, str]]:
    """Read valid JSONL records under a source root."""
    return _collect_jsonl(root, pattern, source, watermark, {})[0]


def collect_checkpoints(
    vault: Path, watermark: datetime | None, limit: int | None = None
) -> list[dict[str, str]]:
    """Extract bullets in the two learning sections of checkpoint notes."""
    root = vault / "20_Checkpoints"
    if not root.is_dir():
        return []
    found = []
    for path in sorted(root.glob("*.md")):
        try:
            stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if watermark is not None and stamp <= watermark:
                continue
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        selected = False
        for line in lines:
            if line.startswith("## "):
                selected = line[3:].strip().casefold() in _HEADINGS
            elif line.startswith("# "):
                selected = False
            elif selected and re.match(r"^\s*[-*+]\s+", line):
                value = re.sub(r"^\s*[-*+]\s+", "", line)
                found.append(_signal("checkpoint", stamp, path, value))
                if limit is not None and len(found) >= limit:
                    return found
    return found


def collect_git(repo: Path, watermark: datetime | None) -> list[dict[str, str]]:
    """Find corrective commits and files edited in more than one recent commit."""
    command = [
        "git",
        "--no-optional-locks",
        "log",
        "--name-only",
        "--format=%x1e%cI%x1f%s%x1f",
        "-n",
        "200",
    ]
    if watermark is not None:
        command.append(f"--since={_iso(watermark)}")
    try:
        result = subprocess.run(
            command, cwd=repo, capture_output=True, text=True, timeout=15, shell=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    commits = []
    for chunk in result.stdout.split("\x1e"):
        if "\x1f" not in chunk:
            continue
        parts = chunk.strip().split("\x1f", 2)
        if len(parts) != 3:
            continue
        raw_stamp, subject, remainder = parts
        stamp = _timestamp(raw_stamp)
        if stamp is None or (watermark is not None and stamp <= watermark):
            continue
        paths = [line.strip() for line in remainder.splitlines() if line.strip()]
        commits.append((stamp, subject, paths))
    counts = Counter(path for _, _, paths in commits for path in set(paths))
    found = []
    for stamp, subject, paths in commits:
        if re.search(r"(?:\bfix:|\brevert\b)", subject, re.IGNORECASE):
            found.append(_signal("git", stamp, repo, subject))
        for path in paths:
            if counts[path] > 1:
                found.append(_signal("git", stamp, repo, f"repeated edit: {path}"))
                counts[path] = 0
    return found


def _gather_signals(
    repo: Path,
    vault: Path,
    home: Path,
    state_dir: Path,
    watermark: datetime | None,
    file_cursors: dict[str, dict[str, int]],
    check: bool = False,
) -> tuple[list[dict[str, str]], dict[str, dict[str, int]]]:
    """Gather signals, stopping at the first match during a check."""
    found = []
    cursors = file_cursors
    sources = (
        (state_dir, "events.jsonl", "bridge_event"),
        (
            home / ".gemini/antigravity-cli/brain",
            "*/.system_generated/logs/*.jsonl",
            "antigravity",
        ),
        (home / ".codex/sessions", "**/*.jsonl", "codex"),
        (home / ".claude/projects", "**/*.jsonl", "claude"),
    )
    if check:
        signals, cursors = _collect_jsonl(*sources[0], watermark, cursors, limit=1)
        if signals:
            return signals, cursors
        signals = collect_checkpoints(vault, watermark, limit=1)
        if signals:
            return signals[:1], cursors
        sources = sources[1:]
    for root, pattern, source in sources:
        signals, cursors = _collect_jsonl(
            root, pattern, source, watermark, cursors, limit=1 if check else None
        )
        found.extend(signals)
        if check and found:
            return found, cursors
    if not check:
        found.extend(collect_checkpoints(vault, watermark))
    found.extend(collect_git(repo, watermark))
    return (
        sorted(found, key=lambda item: item["timestamp"], reverse=True)[
            : 1 if check else MAX_SIGNALS
        ],
        cursors,
    )


def collect_signals(
    repo: Path,
    vault: Path,
    home: Path,
    state_dir: Path,
    watermark: datetime | None = None,
) -> list[dict[str, str]]:
    """Gather at most 50 recent signals from all supported sources."""
    return _gather_signals(repo, vault, home, state_dir, watermark, {})[0]


def load_watermark(path: Path) -> datetime | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    stamp = (
        _timestamp(data.get("timestamp") or data.get("updated_at"))
        if isinstance(data, dict)
        else None
    )
    if stamp is None:
        raise ValueError(f"invalid watermark timestamp: {path}")
    return stamp


def load_file_cursors(path: Path) -> dict[str, dict[str, int]]:
    """Read cursors from a watermark, including legacy timestamp-only files."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    files = data.get("files", {}) if isinstance(data, dict) else {}
    if not isinstance(files, dict):
        return {}
    return {
        key: value
        for key, value in files.items()
        if isinstance(key, str) and isinstance(value, dict)
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--collect", action="store_true")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--vault", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--watermark", type=Path)
    parser.add_argument("--update-watermark", action="store_true")
    args = parser.parse_args(argv)
    if args.check and args.update_watermark:
        parser.error("--check never updates the watermark")
    state_dir = (
        args.state_dir
        or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "frankenbrain" / "state"
    )
    watermark_path = args.watermark or state_dir / "learn-watermark.json"
    try:
        watermark = load_watermark(watermark_path)
        file_cursors = load_file_cursors(watermark_path)
        signals, updated_cursors = _gather_signals(
            args.repo,
            args.vault or args.repo / "vault",
            Path.home(),
            state_dir,
            watermark,
            file_cursors,
            check=args.check,
        )
        if args.update_watermark:
            watermark_path.parent.mkdir(parents=True, exist_ok=True)
            watermark_path.write_text(
                json.dumps(
                    {
                        "timestamp": _iso(datetime.now(timezone.utc)),
                        "files": updated_cursors,
                    }
                )
                + "\n",
                encoding="utf-8",
            )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"learn_collect: {error}", file=sys.stderr)
        return 1
    if args.check:
        counts = dict(Counter(item["source"] for item in signals))
        print(
            json.dumps(
                {
                    "has_signals": bool(signals),
                    "count": len(signals),
                    "by_source": counts,
                }
            )
        )
        return 0 if signals else 2
    print(json.dumps({"signals": signals}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
