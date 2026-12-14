"""Write content to a note in the Obsidian vault."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from src._vault import resolve_note as _resolve_note
from src._vault import write_note_file as _write_note_file
from src.vault_resolve import resolve_vault_arg


def write_note(
    vault: Path, relative_path: str, content: str, force: bool = False
) -> Path:
    """Write *content* to *relative_path* inside *vault*.

    Creates parent directories as needed. Returns the resolved path written.
    Path safety and no-clobber are enforced by the shared writer (U-WRITE-01),
    so this module and ``log_session`` cannot drift apart.

    Raises:
        ValueError: if the path escapes the vault boundary.
        FileExistsError: if the note already exists and *force* is False.
    """
    return _write_note_file(vault, relative_path, content, force=force)


def _read_stdin() -> str:
    if sys.stdin.isatty():
        raise ValueError(
            "No content provided. Use --content, --content-file, or pipe content via stdin."
        )
    buf = getattr(sys.stdin, "buffer", None)
    if buf is not None:
        return buf.read().decode("utf-8")
    return sys.stdin.read()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Write a note to the Obsidian vault.")
    parser.add_argument("note_path", help="Relative path to the note inside the vault.")
    parser.add_argument(
        "--content",
        help="Note content as a string. If omitted, content is read from --content-file or stdin.",
    )
    parser.add_argument(
        "--content-file",
        type=Path,
        default=None,
        help="Path to a UTF-8 file whose contents will be written to the note.",
    )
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
        if args.content is not None and args.content_file is not None:
            raise ValueError("Cannot specify both --content and --content-file.")
        if args.content_file is not None:
            content = args.content_file.read_text(encoding="utf-8")
        elif args.content is not None:
            content = args.content
        else:
            content = _read_stdin()
        path = write_note(
            resolve_vault_arg(args.vault), args.note_path, content, force=args.force
        )
        print(f"Written: {path}")
    except (ValueError, FileExistsError, FileNotFoundError, UnicodeDecodeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
