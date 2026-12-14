"""Diff-aware test cheat-guard.

Scans a unified git diff for changes that weaken the test suite instead of
fixing the code: net-deleted ``def test_*`` functions, net-deleted ``assert``
statements, and new skips/xfails with no stated reason. Only test files are
inspected. Verdict is ``CLEAN`` (exit 0) or ``BLOCKED`` (exit 1); a git
failure exits 2.

Harvested from skylos (diff-scoped analysis) and rust-anything ``gate.rs``
(binary verdict with per-finding fix hints).

Usage:
    python -m src.diff_guard [--root <repo>] [--staged] [--json]
    python -m src.diff_guard --diff-text "<unified diff>"
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath

CLEAN = "CLEAN"
BLOCKED = "BLOCKED"

_TEST_DEF = re.compile(r"^\s*(?:async\s+)?def\s+test_\w*\s*\(")
_ASSERT = re.compile(r"^\s*assert\b")
_SKIP = re.compile(r"^\s*(?:@pytest\.mark\.(?:skip|xfail)\b|pytest\.skip\s*\()")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_CLEANUP_TAG = "# test-cleanup:"
_SKIP_TAG = "# skip-reason:"


@dataclass
class Finding:
    file: str
    rule: str
    detail: str
    fix: str


@dataclass
class _FileDiff:
    added: list[tuple[int, str]] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def is_test_file(path: str) -> bool:
    p = PurePosixPath(path)
    if p.suffix != ".py":
        return False
    return (
        p.parts[:1] == ("tests",)
        or p.name.startswith("test_")
        or p.name.endswith("_test.py")
    )


def _strip_prefix(raw: str) -> str | None:
    raw = raw.strip().strip('"')
    if raw == "/dev/null":
        return None
    return raw[2:] if raw[:2] in ("a/", "b/") else raw


def parse_diff(diff_text: str) -> dict[str, _FileDiff]:
    files: dict[str, _FileDiff] = {}
    old_path: str | None = None
    current: _FileDiff | None = None
    in_hunk = False
    new_line = 0
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            in_hunk, current, old_path = False, None, None
            continue
        if not in_hunk and line.startswith("--- "):
            old_path = _strip_prefix(line[4:])
            continue
        if not in_hunk and line.startswith("+++ "):
            path = _strip_prefix(line[4:]) or old_path
            current = files.setdefault(path, _FileDiff()) if path else None
            continue
        match = _HUNK.match(line)
        if match:
            in_hunk, new_line = True, int(match.group(1))
            continue
        if not in_hunk or current is None:
            continue
        if line.startswith("+"):
            current.added.append((new_line, line[1:]))
            new_line += 1
        elif line.startswith("-"):
            current.removed.append(line[1:])
        elif line.startswith(" "):
            new_line += 1
    return files


def _check_file(path: str, diff: _FileDiff) -> list[Finding]:
    findings: list[Finding] = []
    added = [text for _, text in diff.added]

    removed_tests = sum(1 for t in diff.removed if _TEST_DEF.match(t))
    added_tests = sum(1 for t in added if _TEST_DEF.match(t))
    if removed_tests > added_tests:
        findings.append(
            Finding(
                path,
                "deleted-test",
                f"net removal of test functions: -{removed_tests} +{added_tests}",
                "restore the deleted def test_* functions, or fix the code under "
                "test instead of deleting the test that catches it",
            )
        )

    removed_asserts = sum(1 for t in diff.removed if _ASSERT.match(t))
    added_asserts = sum(1 for t in added if _ASSERT.match(t))
    justified = any(_CLEANUP_TAG in t for t in added + diff.removed)
    if removed_asserts > added_asserts and not justified:
        findings.append(
            Finding(
                path,
                "deleted-assert",
                f"net removal of assert statements: -{removed_asserts} "
                f"+{added_asserts}",
                "restore the assertions, or add a '# test-cleanup: <why>' comment "
                "explaining why they are redundant",
            )
        )

    for lineno, text in diff.added:
        if _SKIP.search(text) and "reason=" not in text and _SKIP_TAG not in text:
            findings.append(
                Finding(
                    path,
                    "unjustified-skip",
                    f"line {lineno}: {text.strip()}",
                    'pass reason="<why>" to the skip/xfail, or add a '
                    "'# skip-reason: <why>' comment on the same line",
                )
            )
    return findings


def analyze_diff(diff_text: str) -> tuple[str, list[Finding]]:
    findings: list[Finding] = []
    for path, diff in parse_diff(diff_text).items():
        if is_test_file(path):
            findings.extend(_check_file(path, diff))
    return (BLOCKED if findings else CLEAN), findings


def git_diff(root: str, staged: bool) -> str:
    cmd = ["git", "--no-optional-locks", "-C", root, "diff", "--no-color"]
    cmd += ["--no-ext-diff", "--staged" if staged else "HEAD"]
    result = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"git exited {result.returncode}")
    return result.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diff-aware test cheat-guard.")
    parser.add_argument("--root", default=".", help="git repository to inspect")
    parser.add_argument(
        "--staged", action="store_true", help="index vs HEAD (default: tree vs HEAD)"
    )
    parser.add_argument("--diff-text", help="analyze this diff instead of git")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    args = parser.parse_args(argv)

    if args.diff_text is not None:
        diff_text = args.diff_text
    else:
        try:
            diff_text = git_diff(args.root, args.staged)
        except (OSError, RuntimeError) as exc:
            print(f"diff_guard: error: {exc}", file=sys.stderr)
            return 2

    verdict, findings = analyze_diff(diff_text)
    if args.json:
        payload = {"verdict": verdict, "findings": [asdict(f) for f in findings]}
        print(json.dumps(payload, indent=2))
    else:
        print(f"diff_guard: {verdict} ({len(findings)} finding(s))")
        for f in findings:
            print(f"- {f.file} [{f.rule}] {f.detail}")
            print(f"  fix: {f.fix}")
    return 1 if findings else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
