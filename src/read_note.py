"""Read a note from the Obsidian vault and print its content or a short summary."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from src._vault import resolve_note as _resolve_note
from src.vault_resolve import resolve_vault_arg


def _summarise(content: str, max_lines: int = 5) -> str:
    """Return first H1 + first paragraph, or first max_lines non-blank lines."""
    lines = content.splitlines()
    heading = next((ln for ln in lines if ln.startswith("# ")), None)

    if heading:
        paragraph_lines: list[str] = []
        for ln in lines[lines.index(heading) + 1 :]:
            if not ln.strip():
                if paragraph_lines:
                    break  # blank line after content = end of first paragraph
            else:
                paragraph_lines.append(ln)
        return "\n".join([heading] + paragraph_lines[:max_lines])

    non_blank = [ln for ln in lines if ln.strip()]
    return "\n".join(non_blank[:max_lines])


def read_note(vault: Path, relative_path: str, summary: bool = False) -> str:
    """Read *relative_path* inside *vault* and return its text.

    Raises:
        ValueError: if the path escapes the vault boundary.
        FileNotFoundError: if the note does not exist.
    """
    note_path = _resolve_note(vault, relative_path)
    if not note_path.exists():
        raise FileNotFoundError(f"Note not found: {note_path}")
    content = note_path.read_text(encoding="utf-8")
    return _summarise(content) if summary else content


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read a note from the Obsidian vault.")
    parser.add_argument("note_path", help="Relative path to the note inside the vault.")
    parser.add_argument(
        "--summary",
        action="store_true",
        help="Print a short summary instead of the full content.",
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
        vault = resolve_vault_arg(args.vault)
        text = read_note(vault, args.note_path, summary=args.summary)
        # D039: full content is emitted byte-exact so bridge exports round-trip.
        sys.stdout.write(text if not args.summary else text + "\n")
    except (ValueError, FileNotFoundError, NotADirectoryError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
