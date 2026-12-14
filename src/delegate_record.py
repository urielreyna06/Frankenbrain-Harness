"""Dispatch record for one delegated attempt, serialized as a JSON line.

Missing values serialize as ``"unknown"`` so a log line never silently drops a
field. Secret-like strings are redacted before anything is written.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

UNKNOWN = "unknown"
REDACTED = "[REDACTED]"

_SECRET_PATTERNS = (
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
        re.DOTALL,
    ),
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"ghp_[A-Za-z0-9]{8,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"github_pat_[A-Za-z0-9_]{8,}"),
    re.compile(r"ghs_[A-Za-z0-9]{8,}"),
    re.compile(r"xox[bp]-[A-Za-z0-9-]{8,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"),
    re.compile(r"(?i)\b(api[_-]?key|key|token|secret|password)\s*:\s*[^\s&\"',]+"),
    re.compile(r"(?i)\b(api[_-]?key|key|token|secret|password)=[^\s&\"']+"),
)


@dataclass(frozen=True)
class DispatchRecord:
    agent: str | None = None
    route: str | None = None
    repo: str | None = None
    cwd: str | None = None
    allowlist: list[str] | None = None
    reason: str | None = None
    exit_status: int | str | None = None
    duration_s: float | None = None
    tokens: int | None = None
    tokens_estimated: bool | None = None
    task_id: str | None = None
    attempt: int | None = None

    def to_json(self) -> str:
        """Single-line JSON with ``None`` as ``"unknown"`` and secrets redacted."""
        data = {key: _or_unknown(value) for key, value in asdict(self).items()}
        return json.dumps(_scrub(data), ensure_ascii=False)

    def append_jsonl(self, path: Path) -> None:
        """Append this record as one line to ``path``, creating parents if needed."""
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(self.to_json() + "\n")


def _or_unknown(value: Any) -> Any:
    return UNKNOWN if value is None else value


def _scrub(value: Any) -> Any:
    if isinstance(value, str):
        return _redact(value)
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    return value


def _redact(text: str) -> str:
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text
