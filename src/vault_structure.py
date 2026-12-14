"""Canonical Obsidian vault structure: ensure, validate, and emit a manifest.

Operations are additive and non-destructive. The vault root is always passed in
as a parameter; it is never hardcoded. Existing notes are never modified.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1

CANONICAL_FOLDERS: tuple[str, ...] = (
    "00_System",
    "10_Specs",
    "20_Checkpoints",
    "30_Skills",
)

MINIMAL_FRONTMATTER_KEYS: tuple[str, ...] = ("title", "type", "tags")

_SYSTEM_FOLDER = "00_System"
_MANIFEST_NAME = "vault_manifest.json"
_SPEC_NAME = "VAULT_SPEC.md"


class VaultRootError(Exception):
    """Raised when the vault root is unusable or a canonical name collides with a file."""


@dataclass(frozen=True)
class StructureReport:
    """Outcome of an ensure_structure run."""

    created_folders: tuple[str, ...]
    existing_folders: tuple[str, ...]
    manifest_written: bool


@dataclass(frozen=True)
class ValidationResult:
    """Outcome of a validate_structure run (never mutates the vault)."""

    is_valid: bool
    missing_folders: tuple[str, ...]
    collisions: tuple[str, ...]
    manifest_ok: bool


def _require_usable_root(root: Path) -> None:
    """Raise VaultRootError if *root* does not exist or is a file."""
    if not root.exists():
        raise VaultRootError(f"vault root does not exist: {root}")
    if root.is_file():
        raise VaultRootError(f"vault root is a file, not a directory: {root}")


def _manifest_payload() -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "canonical_folders": list(CANONICAL_FOLDERS),
        "minimal_frontmatter_keys": list(MINIMAL_FRONTMATTER_KEYS),
    }


def _manifest_text() -> str:
    """Deterministic, byte-stable manifest JSON (sorted keys, no timestamps)."""
    return (
        json.dumps(_manifest_payload(), indent=2, sort_keys=True, ensure_ascii=False)
        + "\n"
    )


def _spec_text() -> str:
    """Deterministic, self-describing vault spec (no timestamps)."""
    lines = [
        "# Vault Specification",
        "",
        f"Schema version: {SCHEMA_VERSION}",
        "",
        "This vault uses a fixed, numbered taxonomy managed by "
        "`src/vault_structure.py`.",
        "Operations are additive and non-destructive; existing notes are never "
        "modified.",
        "",
        "## Canonical folders",
        "",
    ]
    lines += [f"- `{name}/`" for name in CANONICAL_FOLDERS]
    lines += ["", "## Minimal frontmatter keys", ""]
    lines += [f"- `{key}`" for key in MINIMAL_FRONTMATTER_KEYS]
    lines.append("")
    return "\n".join(lines)


def _manifest_needs_refresh(manifest_path: Path) -> bool:
    """True if the manifest is missing, unreadable, or on a different schema version."""
    if not manifest_path.is_file():
        return True
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return True
    return data.get("schema_version") != SCHEMA_VERSION


def _write_system_files(root: Path) -> bool:
    """Write the manifest/spec only when needed. Returns whether the manifest was written."""
    system_dir = root / _SYSTEM_FOLDER
    manifest_path = system_dir / _MANIFEST_NAME
    spec_path = system_dir / _SPEC_NAME

    needs_refresh = _manifest_needs_refresh(manifest_path)
    if needs_refresh:
        manifest_path.write_text(_manifest_text(), encoding="utf-8")
    if needs_refresh or not spec_path.exists():
        spec_path.write_text(_spec_text(), encoding="utf-8")
    return needs_refresh


def ensure_structure(root: Path) -> StructureReport:
    """Idempotently create the canonical folders and system files under *root*.

    Raises:
        VaultRootError: if root is missing, is a file, or a canonical folder
            name is occupied by a file.
    """
    _require_usable_root(root)

    created: list[str] = []
    existing: list[str] = []
    for name in CANONICAL_FOLDERS:
        path = root / name
        if path.is_file():
            raise VaultRootError(f"canonical folder name occupied by a file: {path}")
        if path.is_dir():
            existing.append(name)
        else:
            path.mkdir(parents=True)
            created.append(name)

    manifest_written = _write_system_files(root)
    return StructureReport(
        created_folders=tuple(created),
        existing_folders=tuple(existing),
        manifest_written=manifest_written,
    )


def _manifest_is_valid(manifest_path: Path) -> bool:
    if not manifest_path.is_file():
        return False
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    return data.get("schema_version") == SCHEMA_VERSION and data.get(
        "canonical_folders"
    ) == list(CANONICAL_FOLDERS)


def validate_structure(root: Path) -> ValidationResult:
    """Inspect *root* without mutating it.

    Raises:
        VaultRootError: if root is missing or is a file.
    """
    _require_usable_root(root)

    missing: list[str] = []
    collisions: list[str] = []
    for name in CANONICAL_FOLDERS:
        path = root / name
        if path.is_dir():
            continue
        if path.is_file():
            collisions.append(name)
        else:
            missing.append(name)

    manifest_ok = _manifest_is_valid(root / _SYSTEM_FOLDER / _MANIFEST_NAME)
    is_valid = not missing and not collisions and manifest_ok
    return ValidationResult(
        is_valid=is_valid,
        missing_folders=tuple(missing),
        collisions=tuple(collisions),
        manifest_ok=manifest_ok,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ensure or validate the canonical Obsidian vault structure."
    )
    parser.add_argument(
        "command",
        choices=("ensure", "validate"),
        help="Operation to run.",
    )
    parser.add_argument("root", help="Path to the vault root.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root)

    try:
        if args.command == "ensure":
            report = ensure_structure(root)
            print(
                f"ensured: created={list(report.created_folders)} "
                f"existing={list(report.existing_folders)} "
                f"manifest_written={report.manifest_written}"
            )
            return 0

        result = validate_structure(root)
        print(
            f"valid={result.is_valid} missing={list(result.missing_folders)} "
            f"collisions={list(result.collisions)} manifest_ok={result.manifest_ok}"
        )
        return 0 if result.is_valid else 1
    except VaultRootError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
