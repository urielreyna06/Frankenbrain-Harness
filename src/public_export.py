"""T17: public export whitelist + dry-run (never publishes, never rewrites history).

H09/TD09: the private core includes a ``vault/`` subtree with personal memory
(80 checkpoints, 14 system files, 10 frankenbrain files, specs, dashboards,
templates, copilot prompts). A future public package must NOT export the whole
tree. This module defines the reviewed whitelist of redistributable artifacts
and a read-only dry-run that shows what WOULD be exported.

Invariants:
- Only files tracked by git are candidates (untracked secrets stay out).
- ``PRIVATE_MEMORY`` prefixes are never exported, even if a whitelist entry
  drifts to overlap them (defense in depth).
- The dry-run writes nothing, pushes nothing, and never rewrites history.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

_GIT_TIMEOUT = 10
_GIT_STDERR_LIMIT = 1000

# Redistributable artifacts, reviewed for T17. Everything else in the repo is
# private by default: the whitelist is the complete public surface.
PUBLIC_WHITELIST: tuple[str, ...] = (
    # Public-facing docs (no personal memory)
    "README.md",
    "SETUP.md",
    "AGENT.md",
    "AGENTS.md",
    "GEMINI.md",
    # Bootstrap / runtime / code
    "bootstrap.sh",
    "bin/",
    "src/",
    "tests/",
    # Plugin surface (the only vault subtree that is redistributable)
    ".claude-plugin/plugin.json",
    "vault/30_Skills/skills/",
    "vault/30_Skills/agents/",
)

# Personal memory. Never exported, even if a whitelist entry overlaps.
PRIVATE_MEMORY: tuple[str, ...] = (
    "vault/00_Frankenbrain/",
    "vault/00_System/",
    "vault/10_Specs/",
    "vault/20_Checkpoints/",
    "vault/Dashboards/",
    "vault/Templates/",
    "vault/copilot/",
)


@dataclass(frozen=True)
class ExportItem:
    """One file that WOULD be exported. *dest* is the POSIX path in the export."""

    source: Path
    dest: str


def _tracked_files(root: Path) -> set[str]:
    """POSIX-relative paths of git-tracked files. Untracked files never export."""
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "ls-files"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"git ls-files failed in {root}: {exc}") from exc
    if completed.returncode != 0:
        raise RuntimeError(
            f"git ls-files failed in {root} (exit {completed.returncode}): "
            f"{completed.stderr.strip()[:_GIT_STDERR_LIMIT]}"
        )
    return {line for line in completed.stdout.splitlines() if line.strip()}


def plan_export(root: Path) -> list[ExportItem]:
    """Files that WOULD be exported, deterministic order. Read-only."""
    root = Path(root).resolve()
    tracked = _tracked_files(root)
    items: list[ExportItem] = []
    for entry in PUBLIC_WHITELIST:
        entry = entry.rstrip("/")
        if any(entry.startswith(p.rstrip("/")) for p in PRIVATE_MEMORY):
            continue  # defense in depth: never export private memory
        for rel in sorted(tracked):
            if rel == entry or rel.startswith(entry + "/"):
                items.append(ExportItem(source=root / rel, dest=rel))
    return items


def validate_whitelist(root: Path) -> list[str]:
    """Findings that must be fixed before any real publish. Empty means ready."""
    root = Path(root).resolve()
    findings: list[str] = []
    for entry in PUBLIC_WHITELIST:
        if not (root / entry).exists():
            findings.append(f"missing whitelist entry: {entry}")
    for entry in PUBLIC_WHITELIST:
        entry = entry.rstrip("/")
        for private in PRIVATE_MEMORY:
            private = private.rstrip("/")
            if entry.startswith(private) or private.startswith(entry):
                findings.append(
                    f"whitelist overlaps private memory: {entry} vs {private}"
                )
    if not (root / "LICENSE").exists():
        findings.append(
            "no LICENSE file: add one before any real publish "
            "(all whitelisted artifacts are original work)"
        )
    return findings


def export_dry_run(root: Path) -> int:
    """Print the export plan and validation. Writes nothing. 0 = ready."""
    root = Path(root).resolve()
    items = plan_export(root)
    findings = validate_whitelist(root)
    print(f"Public export dry-run for {root}")
    print(f"  {len(items)} file(s) would be exported")
    for item in items:
        print(f"  {item.dest}")
    if findings:
        print("\nFindings (fix before any real publish):")
        for finding in findings:
            print(f"  - {finding}")
        return 1
    print("\nReady: whitelist valid, no private memory in scope.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Public export whitelist + dry-run. Never publishes and never "
            "rewrites history."
        )
    )
    parser.add_argument("--root", default=".", help="Core repository root.")
    args = parser.parse_args(argv)
    try:
        return export_dry_run(Path(args.root))
    except RuntimeError as exc:
        print(f"public export failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
