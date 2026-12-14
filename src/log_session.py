"""Write a timestamped session note into the Obsidian vault."""

from __future__ import annotations

import argparse
import datetime
import re
import sys
from pathlib import Path

try:
    from src._vault import write_note_file as _write_note_file
    from src.vault_resolve import resolve_vault_arg
except ImportError:
    from _vault import write_note_file as _write_note_file  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

DEFAULT_FOLDER = "20_Checkpoints"


def slugify(text: str) -> str:
    """Convert *text* to a lowercase, hyphen-separated filename slug."""
    text = text.lower().strip()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_]+", "-", text)
    text = re.sub(r"-+", "-", text)
    return text.strip("-")


def make_filename(date: datetime.date, slug: str) -> str:
    """Return a filename of the form ``YYYY-MM-DD_<slug>.md``."""
    return f"{date.isoformat()}_{slug}.md"


def log_session(
    vault: Path,
    slug: str,
    content: str,
    *,
    folder: str = DEFAULT_FOLDER,
    date: datetime.date | None = None,
    force: bool = False,
) -> str:
    """Write a session note and return the vault-relative path.

    Raises:
        ValueError: if *slug* is empty after slugify, or the resolved path
            escapes the vault boundary.
        FileExistsError: if the note already exists and *force* is False.
    """
    effective_date = date or datetime.date.today()
    slug_value = slugify(slug)
    if not slug_value:
        raise ValueError("slug must not be empty after slugify.")
    filename = make_filename(effective_date, slug_value)
    relative_path = f"{folder}/{filename}"
    _write_note_file(vault, relative_path, content, force=force)
    return relative_path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Write a timestamped session note into the Obsidian vault."
    )
    parser.add_argument(
        "slug",
        nargs="?",
        default=None,
        help="Short label for the session (used in filename). Alternatively use --title.",
    )
    parser.add_argument(
        "--title",
        default=None,
        help="Session title / slug (alternative to the positional argument).",
    )
    parser.add_argument(
        "--content",
        help="Note content as a string. If omitted, content is read from stdin.",
    )
    parser.add_argument(
        "--folder",
        default=DEFAULT_FOLDER,
        help=f"Vault folder to write into (default: {DEFAULT_FOLDER}).",
    )
    parser.add_argument(
        "--date",
        type=datetime.date.fromisoformat,
        default=None,
        help="Date override in YYYY-MM-DD format (default: today).",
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
        effective_slug = args.slug or args.title
        if not effective_slug:
            parser.error("provide a slug (positional) or --title")
        if args.content is not None:
            content = args.content
        elif not sys.stdin.isatty():
            content = sys.stdin.read()
        else:
            raise ValueError(
                "No content provided. Use --content or pipe content via stdin."
            )
        relative_path = log_session(
            resolve_vault_arg(args.vault),
            effective_slug,
            content,
            folder=args.folder,
            date=args.date,
            force=args.force,
        )
        print(f"Written: {relative_path}")
    except (ValueError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
