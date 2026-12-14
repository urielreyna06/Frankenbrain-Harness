"""One-shot bootstrap: ensure the canonical vault structure exists and validate it.

Thin composition over `src.vault_structure` — the single source of truth for the
taxonomy, manifest, and validation. This module adds no new structural behaviour.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from src.vault_resolve import describe_resolution
from src.vault_structure import (
    StructureReport,
    ValidationResult,
    VaultRootError,
    ensure_structure,
    validate_structure,
)


def bootstrap_vault(root: Path) -> tuple[StructureReport, ValidationResult]:
    """Ensure the canonical structure under *root*, then validate it.

    Raises:
        VaultRootError: if the root is unusable (missing, a file, or a canonical
            folder name occupied by a file).
    """
    report = ensure_structure(root)
    result = validate_structure(root)
    return report, result


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create and validate the canonical Obsidian vault structure."
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root directory. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        report, result = bootstrap_vault(describe_resolution(args.vault).path)
    except VaultRootError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(
        f"bootstrap: created={list(report.created_folders)} "
        f"existing={list(report.existing_folders)} valid={result.is_valid}"
    )
    return 0 if result.is_valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
