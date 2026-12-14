"""Detect drift between documented bridge commands and their implementation.

Read-only. Scans doc files for ``python3 -m src.<module> ...`` invocations,
verifies each module exists, and (when safe) probes it with ``--help`` to
confirm the documented flags survive the real argparse parser. It never
mutates the repo, the vault, or any file; every probe runs the ``--help``
path only, never a destructive subcommand.

Statuses reported per command:

- ``ok`` -- module exists, ``--help`` runs, every documented flag survives.
- ``absent`` -- the documented module has no file under ``src/``. A dotted
  path resolves through subpackages: ``a.b`` -> ``src/a/b.py``.
- ``import_only`` -- the module exists but exposes no ``__main__`` entry point,
  so it is a library, not an invocable bridge.
- ``import_failed`` -- ``--help`` raised before argparse (import-time error).
- ``help_failed`` -- ``--help`` exited nonzero.
- ``empty_output`` -- ``--help`` exited zero but printed nothing.
- ``syntax_mismatch`` -- ``--help`` works but a documented flag is missing
  from the ``usage:`` line.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

#: Captures dotted module paths (``mi_orquestador.client``) as well as flat
#: ones. Each segment must be non-empty, so a sentence-ending period after an
#: invocation is not swallowed into the module name.
_INVOCATION_RE = re.compile(
    r"python3?\s+-m\s+src\.([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)*)([^\n]*)"
)
_FLAG_RE = re.compile(r"(--[a-z][a-zA-Z0-9-]*)")
#: argparse always supplies --help (rendered as -h in usage); never a mismatch.
_UNIVERSAL_FLAGS = {"--help", "-h"}
_MAIN_GUARD_RE = re.compile(r"if\s+__name__\s*==\s*[\"']__main__[\"']")
_TRACEBACK_RE = re.compile(r"Traceback \(most recent call last\)")

DEFAULT_DOC_PATHS = ("docs/CHEATSHEET_COMMANDS.md", "docs/GUIDE.md")

OK = "ok"
ABSENT = "absent"
IMPORT_ONLY = "import_only"
IMPORT_FAILED = "import_failed"
HELP_FAILED = "help_failed"
EMPTY_OUTPUT = "empty_output"
SYNTAX_MISMATCH = "syntax_mismatch"

STATUSES = (
    OK,
    ABSENT,
    IMPORT_ONLY,
    IMPORT_FAILED,
    HELP_FAILED,
    EMPTY_OUTPUT,
    SYNTAX_MISMATCH,
)


@dataclass(frozen=True)
class CommandCheck:
    """Outcome of verifying one documented invocation against ``src/``."""

    module: str
    doc_flags: tuple[str, ...]
    status: str
    evidence: str


@dataclass(frozen=True)
class DriftReport:
    """Collection of per-command checks for one scan."""

    checks: tuple[CommandCheck, ...]

    @property
    def drift(self) -> tuple[CommandCheck, ...]:
        return tuple(check for check in self.checks if check.status != OK)

    @property
    def clean(self) -> bool:
        return not self.drift


def extract_invocations(doc_text: str) -> list[tuple[str, tuple[str, ...]]]:
    """Return ``(module, doc_flags)`` pairs found in *doc_text*.

    Doc flags are the ``--flag`` tokens on the same line as the invocation;
    placeholder tokens like ``<n>`` are ignored.
    """
    found: dict[str, set[str]] = {}
    for module, rest in _INVOCATION_RE.findall(doc_text):
        flags = sorted(set(_FLAG_RE.findall(rest)) - _UNIVERSAL_FLAGS)
        found.setdefault(module, set()).update(flags)
    return [(module, tuple(sorted(flags))) for module, flags in found.items()]


def scan_docs(
    doc_texts: list[str],
    *,
    src_dir: Path,
    python: str,
) -> DriftReport:
    """Verify every invocation documented across *doc_texts* against *src_dir*."""
    seen: dict[str, tuple[str, ...]] = {}
    for text in doc_texts:
        for module, flags in extract_invocations(text):
            merged = set(seen.get(module, ()))
            merged.update(flags)
            seen[module] = tuple(sorted(merged))

    checks = tuple(
        verify_command(module, flags, src_dir=src_dir, python=python)
        for module, flags in sorted(seen.items())
    )
    return DriftReport(checks=checks)


def verify_command(
    module: str,
    doc_flags: tuple[str, ...],
    *,
    src_dir: Path,
    python: str,
) -> CommandCheck:
    """Classify *module* against the documented *doc_flags* (never mutates)."""
    # A dotted path names a module inside a subpackage: ``a.b`` -> ``src/a/b.py``.
    relative = Path(*module.split(".")).with_suffix(".py")
    module_path = src_dir / relative
    if not module_path.is_file():
        return CommandCheck(module, doc_flags, ABSENT, f"no src/{relative.as_posix()}")

    usage = _probe_usage(module, python=python, src_dir=src_dir)
    if usage is None:
        return CommandCheck(
            module, doc_flags, IMPORT_FAILED, "import-time traceback on --help"
        )

    source = module_path.read_text(encoding="utf-8")
    if _MAIN_GUARD_RE.search(source) is None:
        return CommandCheck(module, doc_flags, IMPORT_ONLY, "no __main__ entry point")

    if usage == "":
        return CommandCheck(
            module, doc_flags, EMPTY_OUTPUT, "--help exited 0 with no output"
        )

    missing = [flag for flag in doc_flags if flag not in usage]
    if missing:
        return CommandCheck(
            module,
            doc_flags,
            SYNTAX_MISMATCH,
            "usage lacks: {missing}".format(missing=", ".join(missing)),
        )
    return CommandCheck(module, doc_flags, OK, "documented flags match usage")


def _probe_usage(module: str, *, python: str, src_dir: Path) -> str | None:
    """Run ``python -m src.<module> --help``; return the full ``usage:`` block.

    Returns ``None`` for an import-time traceback, ``""`` for a silent success,
    and the ``usage:`` line plus its wrapped continuation lines otherwise
    (argparse wraps long option lists, so a single line would miss flags).
    """
    cmd = [python, "-m", f"src.{module}", "--help"]
    try:
        proc = subprocess.run(
            cmd,
            cwd=src_dir.parent,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None
    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        if _TRACEBACK_RE.search(output):
            return None
        return ""
    if not output.strip():
        return ""
    lines = output.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("usage:"):
            block = [line]
            for continuation in lines[i + 1 :]:
                if continuation.strip() == "":
                    break
                block.append(continuation)
            return "\n".join(block)
    return output.strip()


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Verify documented `python3 -m src.<module>` invocations against "
            "the real bridge implementations. Read-only."
        )
    )
    parser.add_argument(
        "--docs",
        nargs="*",
        default=list(DEFAULT_DOC_PATHS),
        help="Doc files to scan (default: docs/CHEATSHEET_COMMANDS.md docs/GUIDE.md).",
    )
    parser.add_argument(
        "--src",
        type=Path,
        default=None,
        help="Path to src/ (default: repo src/).",
    )
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Python interpreter used for --help probes.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    root = args.src if args.src is not None else _default_repo_root() / "src"
    src_dir = root if root.is_dir() else root.parent / "src"

    doc_texts: list[str] = []
    for doc in args.docs:
        path = Path(doc)
        if not path.is_absolute():
            path = _default_repo_root() / path
        if not path.is_file():
            print(f"Error: doc not found: {path}", file=sys.stderr)
            return 2
        doc_texts.append(path.read_text(encoding="utf-8"))

    report = scan_docs(doc_texts, src_dir=src_dir, python=args.python)
    for check in report.checks:
        print(f"{check.module}: {check.status} -- {check.evidence}")
    if not report.drift:
        print(f"OK: {len(report.checks)} command(s) documented = implemented.")
        return 0
    print(
        f"DRIFT: {len(report.drift)} of {len(report.checks)} command(s) diverge.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
