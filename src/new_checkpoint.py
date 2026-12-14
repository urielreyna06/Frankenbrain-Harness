"""Scaffold a daily session checkpoint note in ``20_Checkpoints/``.

Pure ``build_checkpoint`` (the empty handoff skeleton) plus a thin
``create_checkpoint`` that writes via ``log_session`` (folder, naming,
no-clobber, and path safety reused). Idempotent: same (date, slug) -> same path.

Skeleton follows the heading set in vault ``10_Specs/spec-handoff.md``.
Spec: vault ``10_Specs/spec-new-checkpoint.md``.
"""

from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path

try:
    from src.log_session import log_session
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from log_session import log_session  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

DEFAULT_SLUG = "session-checkpoint"

# Bullet sections in spec-handoff order (Decisions is rendered as a pointer).
_BULLET_HEADINGS: tuple[str, ...] = (
    "Done",
    "Remaining",
)
_TRAILING_HEADINGS: tuple[str, ...] = (
    "What should not be repeated",
    "Focus",
    "Next intended block",
    "Next session start point",
)


def build_checkpoint(date: datetime.date, *, title: str | None = None) -> str:
    """Return the deterministic checkpoint skeleton for *date*.

    Carries the canonical frontmatter and the ``spec-handoff`` headings in order,
    with ``## Decisions`` as a pointer to ``[[decision-log]]`` (never a list).
    """
    heading_title = title or f"Checkpoint {date.isoformat()}"
    lines: list[str] = [
        "---",
        f"title: {heading_title}",
        "type: checkpoint",
        "tags: [checkpoint, session]",
        "---",
        "",
        f"# {heading_title}",
        "",
        "Handoff per [[spec-handoff]]. Read [[session-pack]] for the live snapshot",
        "and [[project-context]] to orient.",
        "",
    ]
    for heading in _BULLET_HEADINGS:
        lines += [f"## {heading}", "", "- _TODO_", ""]
    lines += [
        "## Decisions",
        "",
        "Durable decisions live in [[decision-log]] (the single source).",
        "",
    ]
    for heading in _TRAILING_HEADINGS:
        lines += [f"## {heading}", "", "- _TODO_", ""]
    return "\n".join(lines)


def create_checkpoint(
    vault: str | Path,
    *,
    title: str | None = None,
    slug: str | None = None,
    date: datetime.date | None = None,
    force: bool = False,
) -> str:
    """Build today's (or *date*'s) checkpoint and write it under the vault.

    Returns the vault-relative path. The note lands in ``20_Checkpoints/`` as
    ``<date>_<slug>.md`` via ``log_session``.

    Raises:
        ValueError: *slug* empty after slugify, or the path escapes the vault.
        FileExistsError: the note already exists and *force* is False.
    """
    effective_date = date or datetime.date.today()
    content = build_checkpoint(effective_date, title=title)
    return log_session(
        Path(vault),
        slug or DEFAULT_SLUG,
        content,
        date=effective_date,
        force=force,
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scaffold a daily session checkpoint note in 20_Checkpoints/."
    )
    parser.add_argument(
        "--title",
        default=None,
        help="Checkpoint title (default: 'Checkpoint <date>').",
    )
    parser.add_argument(
        "--slug",
        default=None,
        help=f"Filename slug (default: {DEFAULT_SLUG}).",
    )
    parser.add_argument(
        "--date",
        type=datetime.date.fromisoformat,
        default=None,
        help="Date override YYYY-MM-DD (default: today).",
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
        relative_path = create_checkpoint(
            resolve_vault_arg(args.vault),
            title=args.title,
            slug=args.slug,
            date=args.date,
            force=args.force,
        )
        print(f"Created: {relative_path}")
    except (ValueError, FileExistsError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
