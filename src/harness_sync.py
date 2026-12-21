"""Sync the reviewed public surface of FrankenBrain Core to a mirror."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Sequence

from src import privacy_guard, secrets_gate
from src.public_export import (
    PRIVATE_MEMORY,
    ExportItem,
    plan_export,
    validate_whitelist,
)

_PORTABLE_FILES = (
    "LICENSE",
    ".gitignore",
    "vault/.gitignore",
    "requirements.txt",
    "bootstrap.ps1",
    ".env.example",
    ".env.skills.example",
    "assets/banner.svg",
    "config/delegate.example.toml",
    "docs/TEAMMATE-SETUP.md",
    "docs/MIGRATION-FROM-CORE.md",
)
_PORTABLE_DIRS = ("hooks/", "githooks/", ".codex-plugin/")
_FORBIDDEN_FILES = {"config/delegate.toml", ".env", ".env.skills"}
_GIT_STDERR_LIMIT = 1000


def _tracked_files(root: Path) -> set[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git ls-files failed in {root} (exit {result.returncode}): "
            f"{result.stderr.strip()[:_GIT_STDERR_LIMIT]}"
        )
    return {line for line in result.stdout.splitlines() if line}


def _is_private(path: str) -> bool:
    if PurePosixPath(path).name == "README.md":
        return False
    return any(
        path == prefix.rstrip("/") or path.startswith(prefix)
        for prefix in PRIVATE_MEMORY
    )


def build_sync_plan(core_root: Path) -> list[ExportItem]:
    """Return sorted source/destination pairs for the public mirror."""
    core_root = Path(core_root).resolve()
    tracked = _tracked_files(core_root)
    by_dest = {item.dest: item for item in plan_export(core_root)}

    for rel in sorted(tracked):
        if rel == "docs/README-HARNESS.md":
            by_dest["README.md"] = ExportItem(core_root / rel, "README.md")
        if rel in _PORTABLE_FILES or any(
            rel.startswith(prefix) for prefix in _PORTABLE_DIRS
        ):
            by_dest[rel] = ExportItem(core_root / rel, rel)
        if rel.startswith("templates/vault/"):
            dest = rel[len("templates/") :]
            if not dest.startswith("vault/30_Skills/"):
                by_dest[dest] = ExportItem(core_root / rel, dest)

    items: list[ExportItem] = []
    for dest, item in by_dest.items():
        normalized = PurePosixPath(dest).as_posix()
        if (
            normalized.startswith(".frankenbrain/")
            or normalized in _FORBIDDEN_FILES
            or _is_private(normalized)
        ):
            continue
        items.append(item)
    return sorted(items, key=lambda item: item.dest)


def _validate_sync_plan(plan: Sequence[ExportItem], tracked: set[str]) -> None:
    if not plan and tracked:
        raise RuntimeError(
            "empty core sync plan with tracked mirror files; refusing sync"
        )


def _summary(core_root: Path, mirror_root: Path) -> dict[str, int]:
    plan = build_sync_plan(core_root)
    tracked = _tracked_files(mirror_root) if (mirror_root / ".git").exists() else set()
    _validate_sync_plan(plan, tracked)
    planned = {item.dest: item for item in plan}
    added = updated = 0
    for dest, item in planned.items():
        target = mirror_root / PurePosixPath(dest)
        if not target.is_file():
            added += 1
        elif target.read_bytes() != item.source.read_bytes():
            updated += 1
    removed = len(tracked - planned.keys())
    return {"added": added, "updated": updated, "removed": removed, "total": len(plan)}


def sync_to_mirror(
    core_root: Path, mirror_root: Path, *, dry_run: bool = False
) -> dict[str, int]:
    """Synchronize planned files and delete stale tracked mirror files."""
    core_root = Path(core_root).resolve()
    mirror_root = Path(mirror_root).resolve()
    findings = validate_whitelist(core_root)
    if findings:
        raise ValueError("public whitelist validation failed: " + "; ".join(findings))

    summary = _summary(core_root, mirror_root)
    if dry_run:
        return summary

    plan = build_sync_plan(core_root)
    planned = {item.dest for item in plan}
    tracked = _tracked_files(mirror_root) if (mirror_root / ".git").exists() else set()
    _validate_sync_plan(plan, tracked)
    for stale in sorted(tracked - planned):
        target = mirror_root / PurePosixPath(stale)
        if target.is_file() or target.is_symlink():
            target.unlink()
    for item in plan:
        target = mirror_root / PurePosixPath(item.dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item.source, target)
    for directory in sorted(
        (path for path in mirror_root.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        if ".git" in directory.relative_to(mirror_root).parts:
            continue
        try:
            directory.rmdir()
        except OSError:
            pass
    return summary


def _git(root: Path, *args: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, env=env)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core", type=Path, default=Path("."))
    parser.add_argument("--mirror", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--commit", metavar="MSG")
    parser.add_argument("--tag")
    parser.add_argument("--author-name", default="urielreyna06")
    parser.add_argument(
        "--author-email", default="urielreyna06@users.noreply.github.com"
    )
    parser.add_argument("--push", action="store_true")
    args = parser.parse_args(argv)

    try:
        summary = sync_to_mirror(args.core, args.mirror, dry_run=args.dry_run)
        print(", ".join(f"{key}={value}" for key, value in summary.items()))
        if args.dry_run or not args.commit:
            return 0
        if (
            summary["added"] == 0
            and summary["updated"] == 0
            and summary["removed"] == 0
        ):
            return 0
        _git(args.mirror, "add", "-A")
        findings, checked = privacy_guard.scan_repo(args.mirror)
        if findings:
            print(
                f"Privacy scan failed with {len(findings)} finding(s) across {checked} file(s).",
                file=sys.stderr,
            )
            return 1
        if secrets_gate.main(["--tracked", "--root", str(args.mirror)]) != 0:
            return 1
        _git(
            args.mirror,
            "-c",
            f"user.name={args.author_name}",
            "-c",
            f"user.email={args.author_email}",
            "commit",
            "-m",
            args.commit,
        )
        if args.tag:
            _git(args.mirror, "tag", args.tag)
        if args.push:
            _git(args.mirror, "push")
            if args.tag:
                _git(args.mirror, "push", "origin", args.tag)
        return 0
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        print(f"harness sync failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
