"""List notes under a subfolder of the Obsidian vault."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from src._vault import resolve_note as _resolve_note
    from src.vault_resolve import resolve_vault_arg
except ImportError:
    from _vault import resolve_note as _resolve_note  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]


def list_notes(
    vault: Path,
    subfolder: str = ".",
    glob_pattern: str = "**/*.md",
) -> list[str]:
    """Return vault-relative paths of notes matching *glob_pattern* under *subfolder*.

    Raises:
        ValueError: if *subfolder* escapes the vault boundary.
        FileNotFoundError: if *subfolder* does not exist.
        NotADirectoryError: if *subfolder* is a file, not a directory.
    """
    resolved_vault = vault.resolve()
    resolved_sub = _resolve_note(vault, subfolder)

    if not resolved_sub.exists():
        raise FileNotFoundError(f"Subfolder not found: {resolved_sub}")
    if not resolved_sub.is_dir():
        raise NotADirectoryError(f"Not a directory: {resolved_sub}")

    matches = (
        p
        for p in resolved_sub.glob(glob_pattern)
        if p.is_file() and p.resolve().is_relative_to(resolved_vault)
    )
    return sorted(p.relative_to(resolved_vault).as_posix() for p in matches)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="List notes in the Obsidian vault.")
    parser.add_argument(
        "subfolder",
        nargs="?",
        default=".",
        help="Vault-relative subfolder to search (default: vault root).",
    )
    parser.add_argument(
        "--glob",
        default="**/*.md",
        metavar="PATTERN",
        help="Glob pattern relative to subfolder (default: **/*.md).",
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root directory. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        notes = list_notes(resolve_vault_arg(args.vault), args.subfolder, args.glob)
        for note in notes:
            print(note)
    except (ValueError, FileNotFoundError, NotADirectoryError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
