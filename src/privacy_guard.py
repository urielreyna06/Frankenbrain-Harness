"""Block personal notes, host paths, and local PII from being tracked in git.

Scans only git-tracked files (``git -C <root> ls-files -z``) across three rules:
- Rule A: blocked tracked paths (personal vault notes, private config).
- Rule B: structural host-path patterns (Windows/Linux home dirs, WSL mounts)
  on high-risk config, agent, hook, and setup surfaces.
- Rule C: optional local gitignored denylist at
  ``.frankenbrain/privacy-patterns.local`` (case-insensitive literal substrings
  across tracked non-test text files).

Usage:
    python -m src.privacy_guard [--root .] [--json]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

_BLOCKED_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "config/delegate.toml",
        "vault/00_System/topicos2-context.md",
        "vault/00_System/claude-memory-export.md",
        "vault/00_System/active-projects.md",
        "vault/00_System/session-pack.md",
        "vault/00_System/repos-checklist.md",
        "vault/00_System/thermal-diagnosis.md",
        "vault/00_System/linux-migration.md",
        "vault/00_System/project-context.md",
        "vault/00_System/backlog.md",
        "vault/00_System/handoff-local-runtime.md",
    }
)

_BLOCKED_DIR_PREFIXES_WITH_EXCEPTIONS: tuple[str, ...] = (
    "vault/20_Checkpoints/",
    "vault/00_Frankenbrain/",
    "vault/copilot/",
    "vault/Dashboards/",
)

_BLOCKED_DIR_PREFIXES_STRICT: tuple[str, ...] = ("vault/00_System/llm-skills-archive/",)

_HOME_PATH_SURFACES_PREFIXES: tuple[str, ...] = (
    "config/",
    ".claude/",
    ".opencode/",
    "hooks/",
    "vault/00_System/",
    "vault/30_Skills/skills/",
    "vault/30_Skills/agents/",
    "templates/vault/",
)
_HOME_PATH_SURFACES_EXACT: frozenset[str] = frozenset(
    {"docs/TEAMMATE-SETUP.md", ".env.skills.example"}
)
_WSL_MOUNT_SURFACES_PREFIXES: tuple[str, ...] = (
    "config/",
    ".claude/",
    ".opencode/",
    "vault/30_Skills/skills/",
    "vault/30_Skills/agents/",
    "templates/vault/",
)
_WSL_MOUNT_SURFACES_EXACT: frozenset[str] = frozenset({".env.skills.example"})

_WINDOWS_USER_RE = re.compile(r"""[A-Za-z]:\\{1,2}Users\\{1,2}[^\\\s"'`<>%${}]+""")
_LINUX_USER_RE = re.compile(r"/home/[a-zA-Z0-9._-]+/")
_WSL_MOUNT_RE = re.compile(r"/mnt/[a-z](?:/|\b)")

_LOCAL_DENYLIST_REL = Path(".frankenbrain") / "privacy-patterns.local"


@dataclass(frozen=True)
class Finding:
    """One privacy-guard violation. Deliberately carries no matched value."""

    file: str
    rule: str
    hint: str
    line: int | None = None


def list_tracked_files(root: Path) -> list[str]:
    """Return POSIX-normalized git-tracked relative paths under ``root``."""
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        err = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(err or f"git ls-files exited {result.returncode}")
    raw = result.stdout.decode("utf-8", errors="replace")
    return [entry.replace("\\", "/") for entry in raw.split("\x00") if entry]


def _is_readme_or_example(rel_path: str) -> bool:
    name = PurePosixPath(rel_path).name
    return name == "README.md" or ".example." in name


def _check_rule_a(rel_path: str) -> Finding | None:
    if rel_path in _BLOCKED_EXACT_PATHS:
        if rel_path == "config/delegate.toml":
            hint = (
                "Untrack with `git rm --cached config/delegate.toml`; "
                "only config/delegate.example.toml may be committed."
            )
        else:
            hint = (
                f"Untrack personal note with `git rm --cached {rel_path}` "
                "and keep it gitignored locally."
            )
        return Finding(file=rel_path, rule="blocked-path", hint=hint)

    for prefix in _BLOCKED_DIR_PREFIXES_STRICT:
        if rel_path.startswith(prefix):
            return Finding(
                file=rel_path,
                rule="blocked-path",
                hint=(
                    f"Untrack archived personal content with "
                    f"`git rm --cached {rel_path}`."
                ),
            )

    for prefix in _BLOCKED_DIR_PREFIXES_WITH_EXCEPTIONS:
        if rel_path.startswith(prefix) and not _is_readme_or_example(rel_path):
            return Finding(
                file=rel_path,
                rule="blocked-path",
                hint=(
                    f"Untrack with `git rm --cached {rel_path}`; "
                    f"only README.md or *.example.* files are allowed under {prefix}."
                ),
            )

    return None


def _is_home_path_surface(rel_path: str) -> bool:
    return rel_path in _HOME_PATH_SURFACES_EXACT or rel_path.startswith(
        _HOME_PATH_SURFACES_PREFIXES
    )


def _is_wsl_mount_surface(rel_path: str) -> bool:
    return rel_path in _WSL_MOUNT_SURFACES_EXACT or rel_path.startswith(
        _WSL_MOUNT_SURFACES_PREFIXES
    )


def _read_text_file(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _load_local_denylist(root: Path) -> list[str]:
    denylist_path = root / _LOCAL_DENYLIST_REL
    if not denylist_path.is_file():
        return []
    text = denylist_path.read_text(encoding="utf-8", errors="replace")
    patterns: list[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        patterns.append(stripped.casefold())
    return patterns


def _check_rule_b(rel_path: str, text: str) -> list[Finding]:
    check_home = _is_home_path_surface(rel_path)
    check_wsl = _is_wsl_mount_surface(rel_path)
    if not (check_home or check_wsl):
        return []

    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if check_home and _WINDOWS_USER_RE.search(line):
            findings.append(
                Finding(
                    file=rel_path,
                    line=lineno,
                    rule="windows-user-path",
                    hint=(
                        "Replace hardcoded Windows user path with an env var "
                        "or placeholder (e.g. %USERPROFILE% or <user>)."
                    ),
                )
            )
        if check_home and _LINUX_USER_RE.search(line):
            findings.append(
                Finding(
                    file=rel_path,
                    line=lineno,
                    rule="linux-user-path",
                    hint=(
                        "Replace hardcoded Linux home path with $HOME "
                        "or placeholder (e.g. /home/<user>/)."
                    ),
                )
            )
        if check_wsl and _WSL_MOUNT_RE.search(line):
            findings.append(
                Finding(
                    file=rel_path,
                    line=lineno,
                    rule="wsl-mount-path",
                    hint=(
                        "Remove hardcoded WSL drive mount path (/mnt/<drive>/) "
                        "from tracked config."
                    ),
                )
            )
    return findings


def _check_rule_c(rel_path: str, text: str, patterns: list[str]) -> list[Finding]:
    if not patterns or rel_path.startswith("tests/"):
        return []

    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        lowered = line.casefold()
        if any(pattern in lowered for pattern in patterns):
            findings.append(
                Finding(
                    file=rel_path,
                    line=lineno,
                    rule="local-denylist",
                    hint=(
                        "Remove personal identifier matching "
                        ".frankenbrain/privacy-patterns.local."
                    ),
                )
            )
    return findings


def scan_repo(root: Path) -> tuple[list[Finding], int]:
    """Scan all git-tracked files under ``root`` and return ``(findings, count)``."""
    tracked = list_tracked_files(root)
    local_patterns = _load_local_denylist(root)
    findings: list[Finding] = []

    for rel_path in tracked:
        rule_a = _check_rule_a(rel_path)
        if rule_a is not None:
            findings.append(rule_a)

        needs_b = _is_home_path_surface(rel_path) or _is_wsl_mount_surface(rel_path)
        needs_c = bool(local_patterns) and not rel_path.startswith("tests/")
        if not (needs_b or needs_c):
            continue

        text = _read_text_file(root / rel_path)
        if text is None:
            continue

        if needs_b:
            findings.extend(_check_rule_b(rel_path, text))
        if needs_c:
            findings.extend(_check_rule_c(rel_path, text, local_patterns))

    return findings, len(tracked)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify no personal notes, host paths, or local PII are tracked."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="Git repository root to scan (default: current directory).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON report.",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()

    try:
        findings, tracked_count = scan_repo(root)
    except RuntimeError as exc:
        if args.json:
            print(
                json.dumps(
                    {"ok": False, "error": str(exc), "tracked_files": 0, "findings": []}
                )
            )
        else:
            print(f"ERROR: privacy-guard failed: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(
            json.dumps(
                {
                    "ok": len(findings) == 0,
                    "tracked_files": tracked_count,
                    "findings": [asdict(f) for f in findings],
                },
                ensure_ascii=False,
            )
        )
        return 0 if not findings else 1

    if not findings:
        print(f"OK: privacy-guard passed ({tracked_count} tracked files checked)")
        return 0

    print(
        f"FAIL: privacy-guard found {len(findings)} issue(s) "
        f"across {tracked_count} tracked files:"
    )
    for finding in findings:
        loc = f"{finding.file}:{finding.line}" if finding.line else finding.file
        print(f"  {loc} [{finding.rule}] {finding.hint}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
