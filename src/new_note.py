"""Scaffold a typed vault note with canonical frontmatter in its correct folder.

Pure ``build_note`` (relpath + content) plus a thin ``create_note`` that writes
via ``write_note`` (path safety + no-clobber reused). Filenames use ``slugify``.

Spec: vault ``10_Specs/spec-new-note.md``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from src.log_session import slugify
    from src.vault_resolve import resolve_vault_arg
    from src.write_note import write_note
except ImportError:  # pragma: no cover - direct-invocation fallback
    from log_session import slugify  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]
    from write_note import write_note  # type: ignore[no-redef]

# kind -> (folder, filename prefix, frontmatter type, tags)
NOTE_KINDS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "spec": ("10_Specs", "spec-", "spec", ("spec",)),
    "impl": ("30_Skills", "impl-", "skill", ("skill", "implementation")),
    "system": ("00_System", "", "note", ("system",)),
}


def build_note(kind: str, title: str) -> tuple[str, str]:
    """Return ``(vault-relative-path, content)`` for a new *kind* note.

    Raises:
        ValueError: unknown *kind*, or *title* empty (before/after slugify).
    """
    if kind not in NOTE_KINDS:
        raise ValueError(f"unknown kind: {kind!r}. choose from {sorted(NOTE_KINDS)}")
    if not title or not title.strip():
        raise ValueError("title must not be empty")
    folder, prefix, note_type, tags = NOTE_KINDS[kind]
    slug = slugify(title)
    if not slug:
        raise ValueError("title must not be empty after slugify")

    clean_title = title.strip()
    relative_path = f"{folder}/{prefix}{slug}.md"
    content = (
        "---\n"
        f"title: {clean_title}\n"
        f"type: {note_type}\n"
        f"tags: [{', '.join(tags)}]\n"
        "---\n\n"
        f"# {clean_title}\n"
    )
    return relative_path, content


def create_note(
    vault: str | Path, kind: str, title: str, *, force: bool = False
) -> str:
    """Build and write a typed note; return its vault-relative path."""
    relative_path, content = build_note(kind, title)
    write_note(Path(vault), relative_path, content, force=force)
    return relative_path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scaffold a typed vault note with canonical frontmatter."
    )
    parser.add_argument("kind", choices=sorted(NOTE_KINDS), help="Note kind.")
    parser.add_argument("title", help="Human-readable note title.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite the note if it already exists.",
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
        relative_path = create_note(
            resolve_vault_arg(args.vault), args.kind, args.title, force=args.force
        )
        print(f"Created: {relative_path}")
    except (ValueError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
