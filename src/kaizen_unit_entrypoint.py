"""U-KUE-01: Kaizen Unit Entrypoint.

One command to start a work unit: create the task SPEC (via
``kaizen_task_spec_generator``), generate ``session_id`` / ``run_id``, and
print a ready-to-paste ``kaizen_session_runner`` command for the session that
implements the unit.

It never runs the runner, never calls B13, and never writes to the vault.

Failure modes (SPEC U-KUE-01):
- F1 generate_spec raises FileExistsError -> stderr + exit 1.
- F2 output-dir not creatable (OSError) -> stderr + exit 1.
- F3 missing --id/--title -> argparse exits 2.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

try:
    from src.kaizen_task_spec_generator import (
        DEFAULT_OUTPUT_DIR as _DEFAULT_OUTPUT_DIR,
        _slugify,
        generate_spec,
    )
    from src.vault_resolve import resolve_vault_arg
except ImportError:
    from kaizen_task_spec_generator import (  # type: ignore[no-redef]
        DEFAULT_OUTPUT_DIR as _DEFAULT_OUTPUT_DIR,
        _slugify,
        generate_spec,
    )
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

#: Imported, not restated. Two modules spelling out the same default is two
#: defaults that happen to agree today (R1 / FB-SPEC-01).
DEFAULT_OUTPUT_DIR = _DEFAULT_OUTPUT_DIR


def _new_ids() -> tuple[str, str]:
    """Return a fresh ``(session_id, run_id)`` pair."""
    return f"ses_{uuid.uuid4().hex}", f"run_{uuid.uuid4().hex}"


def build_unit_plan(
    task_id: str,
    title: str,
    area: str | None,
    vault: Path,
    output_dir: Path,
    *,
    dry_run: bool = False,
) -> tuple[Path, str, str, str]:
    """Build the SPEC path, session ids and a suggested runner command.

    Returns ``(spec_path, session_id, run_id, command_str)``. Under *dry_run*
    the SPEC is not created; *spec_path* is the planned path (same naming
    convention as ``generate_spec``).
    """
    if dry_run:
        spec_path = Path(output_dir) / f"{task_id}_{_slugify(title)}.md"
    else:
        spec_path = generate_spec(task_id, title, area, output_dir)

    session_id, run_id = _new_ids()

    command_str = (
        "python3 -m src.kaizen_session_runner \\\n"
        f"  --vault {vault} \\\n"
        f"  --session-id {session_id} \\\n"
        f"  --run-id {run_id} \\\n"
        "  --update-session-pack \\\n"
        f"  --checkpoint {task_id} \\\n"
        "  --test-count <TEST_COUNT> \\\n"
        f"  --files-touched '{spec_path} — SPEC de la unidad'\n"
    )

    return spec_path, session_id, run_id, command_str


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Kaizen Unit Entrypoint: create a task SPEC and print the "
            "kaizen_session_runner command that will implement it."
        )
    )
    parser.add_argument("--id", required=True, help="Task ID, e.g. U-KUE-01.")
    parser.add_argument("--title", required=True, help="Short task title.")
    parser.add_argument(
        "--area", default=None, help="Scope area, e.g. telemetry, bridges, docs."
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Output directory for the SPEC (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Do not create the SPEC; only print planned path and command.",
    )
    return parser


def run_from_args(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        spec_path, session_id, run_id, command_str = build_unit_plan(
            args.id,
            args.title,
            args.area,
            resolve_vault_arg(args.vault),
            args.output_dir,
            dry_run=args.dry_run,
        )
    except FileExistsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: cannot write spec: {exc}", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"dry-run: SPEC planeada: {spec_path}")
    else:
        print(f"SPEC creada: {spec_path}")
    print(f"session_id: {session_id}")
    print(f"run_id: {run_id}")
    print("# Comando sugerido para kaizen_session_runner (no ejecutado):")
    print(command_str, end="")
    return 0


if __name__ == "__main__":
    sys.exit(run_from_args())
