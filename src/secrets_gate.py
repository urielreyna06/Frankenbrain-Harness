"""Fail the build when a credential is staged or tracked.

Design constraint, from the FrankenBrain-Lite audit (2026-09-08): the upstream
gate excluded ``docs/`` and printed the offending line verbatim. Both are
defects. This gate covers every tracked path, ``docs/`` included, and reports
only *path, line, kind*.

The value is not omitted by formatting convention -- :class:`Finding` has no
field to hold it, so a report cannot leak one even if a caller tries.

What is scanned is the *index*, never the working tree. ``--staged`` scans the
index version of files with staged changes (added, copied, modified);
``--tracked`` scans the index version of every tracked file. A file that is
clean on disk can still carry a different staged blob, and a blob that cannot
be read, is oversized, or is binary is reported as skipped -- never silently
converted into a clean verdict.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

MAX_BYTES = 2_000_000
"""Skip anything larger; a credential does not live in a multi-MB blob."""

VERDICT_CLEAN = "CLEAN"
VERDICT_BLOCKED = "BLOCKED"
VERDICT_ERROR = "ERROR"

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}")),
    (
        "github-token",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{22,}"),
    ),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("private-key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    ("bearer-token", re.compile(r"(?i)authorization:\s*bearer\s+[A-Za-z0-9._\-]{20,}")),
    (
        "generic-secret",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|token|password|passwd|passphrase)\b"
            r"\s*[:=]\s*[\"']([^\"'\s]{12,})[\"']"
        ),
    ),
)

_PLACEHOLDER = re.compile(
    r"(?i)^(?:"
    r"replace[_-]?me|change[_-]?me|your[_-].*|<.*>|\$\{.*\}|"
    r"x{4,}|y{4,}|z{4,}|\.{3,}|\*{3,}|"
    r".*(?:example|placeholder|dummy|sample|redacted|omitted|todo).*"
    r")$"
)

ALLOW_MARKER = "secrets-gate: allow"
"""Inline, per-line exemption.

A gate with no escape hatch is a gate someone disables wholesale the first
time it fires on a test fixture. Scoping the exemption to one line keeps every
one of them visible in the diff, where a reviewer can challenge it.
"""


@dataclass(frozen=True)
class Finding:
    """One suspected credential. Deliberately carries no value field."""

    path: str
    line: int
    kind: str


@dataclass(frozen=True)
class Skipped:
    """A path the gate could not scan. Reported, never silently dropped."""

    path: str
    reason: str  # "missing" | "oversize" | "binary"


def _is_placeholder(value: str) -> bool:
    """True for the obviously fake values that belong in a .env.example."""
    if _PLACEHOLDER.match(value.strip()):
        return True
    # A single repeated character is never a real credential.
    stripped = value.strip()
    return len(set(stripped)) <= 2 and len(stripped) >= 4


def scan_text(text: str, path: str) -> list[Finding]:
    """Return one finding per (line, kind) match in ``text``."""
    findings: list[Finding] = []

    for number, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue
        for kind, pattern in _PATTERNS:
            match = pattern.search(line)
            if not match:
                continue
            captured = match.group(1) if match.groups() else match.group(0)
            if _is_placeholder(captured):
                continue
            findings.append(Finding(path=path, line=number, kind=kind))

    return findings


def _decode_text(content: bytes) -> str | None:
    """Decode UTF-8 text, returning None for binary content (NUL byte or invalid UTF-8)."""
    if b"\x00" in content:
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def scan_paths(paths: Iterable[Path], root: Path) -> list[Finding]:
    """Scan ``paths`` relative to ``root``, skipping unreadable blobs.

    Working-tree helper for non-git directories. The git modes in :func:`main`
    use :func:`scan_blobs` instead, which reads the index and reports skipped
    files instead of dropping them silently.
    """
    findings: list[Finding] = []

    for relative in paths:
        absolute = root / relative
        try:
            if not absolute.is_file() or absolute.stat().st_size > MAX_BYTES:
                continue
            raw = absolute.read_bytes()
        except OSError:
            continue  # missing or unreadable -- nothing to scan
        text = _decode_text(raw)
        if text is None:
            continue  # binary (NUL byte or non-UTF8) -- nothing to scan
        findings.extend(scan_text(text, relative.as_posix()))

    return findings


def _git_lines(root: Path, *args: str) -> list[Path]:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return [Path(line) for line in result.stdout.splitlines() if line]


def tracked_paths(root: Path) -> list[Path]:
    """Every file git tracks, docs/ included."""
    return _git_lines(root, "ls-files")


def staged_paths(root: Path) -> list[Path]:
    """Files staged for the next commit (added, copied, modified)."""
    return _git_lines(root, "diff", "--cached", "--name-only", "--diff-filter=ACM")


def _index_entries(root: Path) -> list[tuple[Path, str]]:
    """(path, index blob sha) for every tracked file, from ``ls-files --stage``.

    The sha is the exact object git would commit, so scanning it never confuses
    the working tree with the revision.
    """
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--stage"],
        capture_output=True,
        text=True,
        check=True,
    )
    entries: list[tuple[Path, str]] = []
    for line in result.stdout.splitlines():
        meta, _, path = line.partition("\t")
        if not path:
            continue
        parts = meta.split()
        if len(parts) >= 2:
            entries.append((Path(path), parts[1]))
    return entries


def _staged_entries(root: Path) -> list[tuple[Path, str]]:
    """Index entries whose path has staged changes (added, copied, modified)."""
    staged = set(staged_paths(root))
    return [(path, sha) for path, sha in _index_entries(root) if path in staged]


def _read_blobs(root: Path, shas: Sequence[str]) -> dict[str, bytes]:
    """Read index blobs in one ``git cat-file --batch`` call.

    A sha missing from the object store is simply absent from the result; the
    caller reports it as a coverage gap.
    """
    if not shas:
        return {}
    result = subprocess.run(
        ["git", "-C", str(root), "cat-file", "--batch"],
        input="".join(f"{sha}\n" for sha in shas).encode("ascii"),
        capture_output=True,
        check=True,
    )
    blobs: dict[str, bytes] = {}
    data = result.stdout
    pos = 0
    for sha in shas:
        header_end = data.find(b"\n", pos)
        if header_end == -1:
            break
        header = data[pos:header_end].decode("ascii", errors="replace")
        pos = header_end + 1
        parts = header.split()
        if len(parts) == 3 and parts[1] == "blob":
            size = int(parts[2])
            blobs[sha] = data[pos : pos + size]
            pos += size + 1
        else:
            next_header = data.find(b"\n", pos)
            if next_header == -1:
                break
            pos = next_header + 1
    return blobs


def scan_blobs(
    entries: Sequence[tuple[Path, str]], root: Path
) -> tuple[list[Finding], list[Skipped]]:
    """Scan the exact index blobs. Returns ``(findings, skipped)``."""
    findings: list[Finding] = []
    skipped: list[Skipped] = []
    if not entries:
        return findings, skipped

    blobs = _read_blobs(root, [sha for _, sha in entries])
    for path, sha in entries:
        content = blobs.get(sha)
        if content is None:
            skipped.append(Skipped(path=path.as_posix(), reason="missing"))
            continue
        if len(content) > MAX_BYTES:
            skipped.append(Skipped(path=path.as_posix(), reason="oversize"))
            continue
        text = _decode_text(content)
        if text is None:
            skipped.append(Skipped(path=path.as_posix(), reason="binary"))
            continue
        findings.extend(scan_text(text, path.as_posix()))

    return findings, skipped


def compute_verdict(
    findings: Sequence[Finding], skipped: Sequence[Skipped] = ()
) -> str:
    """Return VERDICT_BLOCKED when findings or skipped files exist, else VERDICT_CLEAN."""
    return VERDICT_BLOCKED if findings or skipped else VERDICT_CLEAN


def format_json_report(
    findings: Sequence[Finding],
    skipped: Sequence[Skipped] = (),
    *,
    verdict: str | None = None,
    error: str | None = None,
) -> str:
    """Render findings as JSON. Never includes a secret value."""
    resolved_verdict = verdict or compute_verdict(findings, skipped)
    payload: dict[str, object] = {
        "verdict": resolved_verdict,
        "findings_count": len(findings),
        "findings": [
            {"file": finding.path, "line": finding.line, "rule": finding.kind}
            for finding in findings
        ],
    }
    if skipped:
        payload["skipped"] = [
            {"file": item.path, "reason": item.reason} for item in skipped
        ]
    if error is not None:
        payload["error"] = error
    return json.dumps(payload)


def format_report(findings: Sequence[Finding], skipped: Sequence[Skipped] = ()) -> str:
    """Render findings as path/line/kind. Never includes a value."""
    lines: list[str] = []
    if findings:
        lines.append(f"secrets-gate: {len(findings)} finding(s). Values are not shown.")
        for finding in findings:
            lines.append(f"  {finding.path}:{finding.line}  {finding.kind}")
        lines.append("Rotate anything real, then remove it from the tree and history.")
    else:
        lines.append("secrets-gate: 0 findings.")
    if skipped:
        lines.append(f"Skipped ({len(skipped)} not scanned):")
        for item in skipped:
            lines.append(f"  {item.path}  {item.reason}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fail when a credential is staged or tracked."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--staged",
        action="store_true",
        help="Scan the index version of files staged for commit (default).",
    )
    mode.add_argument(
        "--tracked",
        action="store_true",
        help="Scan the index version of every tracked file.",
    )
    parser.add_argument("--root", default=".", help="Repository root.")
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit machine-readable JSON output with verdict and findings.",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    try:
        entries = _index_entries(root) if args.tracked else _staged_entries(root)
        findings, skipped = scan_blobs(entries, root)
    except subprocess.CalledProcessError as exc:
        message = f"cannot read repository at {root}: {exc}"
        if args.json_output:
            print(format_json_report([], verdict=VERDICT_ERROR, error=message))
        else:
            print(f"secrets-gate: {message}", file=sys.stderr)
        return 2

    if args.json_output:
        print(format_json_report(findings, skipped))
    else:
        print(format_report(findings, skipped))
    return 1 if findings or skipped else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
