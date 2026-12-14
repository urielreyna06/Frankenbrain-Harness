"""List the most-recently-modified vault notes for fast session re-entry.

Pure ranking core (``select_recent`` over ``NoteEntry`` records) plus a thin
filesystem layer (``list_recent``) that walks the vault and reads each note's
modification time only — never its content, so it is safe to run while other
terminals are writing notes. Read-only.

Spec: vault ``10_Specs/spec-recent-notes.md``.
"""

from __future__ import annotations

import argparse
import datetime
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    from src._vault import resolve_note
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import resolve_note  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

DEFAULT_LIMIT = 10


@dataclass(frozen=True)
class NoteEntry:
    """A note and its modification time (epoch seconds)."""

    path: str
    mtime: float


def select_recent(
    entries: list[NoteEntry], limit: int = DEFAULT_LIMIT
) -> list[NoteEntry]:
    """Return the *limit* most recently modified entries.

    Sorted by mtime descending, ties broken by path ascending (deterministic).

    Raises:
        ValueError: *limit* is not positive.
    """
    if limit <= 0:
        raise ValueError("limit must be positive")
    return sorted(entries, key=lambda e: (-e.mtime, e.path))[:limit]


def list_recent(
    vault: str | Path,
    *,
    limit: int = DEFAULT_LIMIT,
    folder: str | None = None,
) -> list[NoteEntry]:
    """Return the *limit* most recently modified ``.md`` notes under *vault*.

    When *folder* is given, only that subtree is scanned (path-escape checked
    via :func:`resolve_note`). A missing base directory yields ``[]``.
    """
    root = Path(vault).resolve()
    base = resolve_note(Path(vault), folder) if folder else root
    if not base.exists():
        return []
    entries = [
        NoteEntry(path.resolve().relative_to(root).as_posix(), path.stat().st_mtime)
        for path in base.rglob("*.md")
    ]
    return select_recent(entries, limit)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="List the most-recently-modified vault notes."
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"How many notes to show (default: {DEFAULT_LIMIT}).",
    )
    parser.add_argument(
        "--folder",
        default=None,
        help="Restrict to a vault subfolder (default: whole vault).",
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
        entries = list_recent(
            resolve_vault_arg(args.vault), limit=args.limit, folder=args.folder
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    for entry in entries:
        stamp = datetime.datetime.fromtimestamp(entry.mtime).strftime("%Y-%m-%d %H:%M")
        print(f"{stamp}  {entry.path}")
    print(f"{len(entries)} note(s).", file=sys.stderr)


if __name__ == "__main__":
    main()
