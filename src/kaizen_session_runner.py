"""U-KSR-01: Kaizen Session Runner (minimal).

Emits canonical session telemetry (``session_started`` / ``session_finished``,
U4 envelope) and optionally consolidates the session state into the vault via
the B13 bridge (``update_session_pack`` with ``--expect-head`` semantics).

Invariants:
- The runner never writes to the vault directly. B13 is the only path that
  touches ``00_System/session-pack.md``.
- Telemetry always uses the canonical envelope from ``src.telemetry``.

Failure modes (SPEC U-KSR-01):
- F1 telemetry not writable -> stderr + exit != 0, B13 is NOT called.
- F2 ``VaultMovedError`` from B13 (staleness / dirty target) -> session marked
  ``error``, exit != 0, ``session-pack.md`` untouched.
- F3 vault outside git / HEAD unreadable -> fail-open (matches B13): passed to
  the bridge as ``expect_head=None`` and flagged in telemetry.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import uuid
from pathlib import Path

try:
    from src._vault import DEFAULT_VAULT
    from src.telemetry import emit_event
    from src.update_session_pack import VaultMovedError

    #: B13 bridge. Imported under an alias so the ``update_session_pack``
    #: keyword parameter of :func:`run` does not shadow it.
    from src.update_session_pack import update_session_pack as _update_session_pack
    from src.vault_resolve import resolve_vault_arg
    from src.workspace import resolve_default_telemetry_path
except ImportError:
    from _vault import DEFAULT_VAULT  # type: ignore[no-redef]
    from telemetry import emit_event  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]
    from update_session_pack import VaultMovedError  # type: ignore[no-redef]

    from update_session_pack import (  # type: ignore[no-redef]
        update_session_pack as _update_session_pack,
    )

RUNTIME = "local-cli"
AGENT = "kaizen-session-runner"
MODEL = "n/a"

#: Single configured telemetry destination (M06/TD14): the workspace
#: descriptor's ``defaults.telemetry.path`` resolved against the vault, falling
#: back to the historical ``<vault>/.frankenbrain/telemetry.jsonl``.
DEFAULT_TELEMETRY_PATH, DEFAULT_TELEMETRY_SOURCE = resolve_default_telemetry_path()


def _read_vault_head(vault: Path) -> str | None:
    """Return the vault's current HEAD, or ``None`` when unreadable.

    ``None`` covers not-a-repository, unborn HEAD, and git being unavailable --
    the same fail-open stance as ``update_session_pack._current_head``.
    """
    try:
        completed = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def run(
    *,
    session_id: str,
    run_id: str,
    vault: Path = DEFAULT_VAULT,
    update_session_pack: bool = False,
    dry_run: bool = False,
    telemetry_path: Path | None = None,
    checkpoint_name: str | None = None,
    test_count: int | None = None,
    black_clean: bool = True,
    black_files: int = 0,
    snapshot: bool = False,
    files_touched: list[str] | None = None,
    open_questions: list[str] | None = None,
    expect_head: str | None = None,
) -> int:
    """Run one Kaizen session: emit start/finish telemetry, optionally B13.

    Returns the process exit code (0 on success, non-zero on failure). Never
    writes to the vault except through :func:`update_session_pack`.
    """
    if telemetry_path is None:
        telemetry_path = Path(
            os.environ.get("FB_TELEMETRY_PATH", str(DEFAULT_TELEMETRY_PATH))
        )
    files_touched = files_touched or []
    open_questions = open_questions or []

    try:
        emit_event(
            telemetry_path,
            "session_started",
            payload={
                "update_session_pack": update_session_pack,
                "dry_run": dry_run,
            },
            session_id=session_id,
            run_id=run_id,
            runtime=RUNTIME,
            agent=AGENT,
            model=MODEL,
        )
    except OSError as exc:
        print(
            f"error: cannot write telemetry at {telemetry_path}: {exc}",
            file=sys.stderr,
        )
        return 1

    result_status = "success"
    result_payload: dict = {}
    exit_code = 0

    if update_session_pack and not dry_run:
        head = expect_head if expect_head is not None else _read_vault_head(vault)
        emit_event(
            telemetry_path,
            "vault_write_proposed",
            payload={
                "path": "00_System/session-pack.md",
                "expect_head": head,
                "fail_open": head is None,
            },
            session_id=session_id,
            run_id=run_id,
            runtime=RUNTIME,
            agent=AGENT,
            model=MODEL,
        )
        try:
            _update_session_pack(
                vault,
                checkpoint_name or "",
                files_touched,
                open_questions,
                test_count=test_count or 0,
                black_clean=black_clean,
                black_files=black_files,
                snapshot=snapshot,
                expect_head=head,
                telemetry_path=telemetry_path,
                session_id=session_id,
                run_id=run_id,
            )
        except VaultMovedError as exc:
            result_status = "error"
            exit_code = 1
            result_payload = {
                "error": "vault_moved",
                "reason": exc.reason,
                "expected_head": exc.expected_head,
                "actual_head": exc.actual_head,
                "retryable": exc.retryable,
                "requires_human_review": exc.requires_human_review,
            }
            print(f"error: {exc}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 -- controlled boundary
            result_status = "error"
            exit_code = 1
            result_payload = {"error": type(exc).__name__}
            print(f"error: B13 failed: {exc}", file=sys.stderr)
    elif update_session_pack and dry_run:
        emit_event(
            telemetry_path,
            "vault_write_proposed",
            payload={
                "path": "00_System/session-pack.md",
                "skipped": True,
                "reason": "dry_run",
            },
            session_id=session_id,
            run_id=run_id,
            runtime=RUNTIME,
            agent=AGENT,
            model=MODEL,
        )

    try:
        emit_event(
            telemetry_path,
            "session_finished",
            payload=result_payload,
            result_status=result_status,
            session_id=session_id,
            run_id=run_id,
            runtime=RUNTIME,
            agent=AGENT,
            model=MODEL,
        )
    except OSError as exc:
        print(
            f"error: cannot write session_finished telemetry at {telemetry_path}: "
            f"{exc}",
            file=sys.stderr,
        )
        return 1

    return exit_code


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Kaizen Session Runner: emit canonical session telemetry and "
            "optionally consolidate the session-pack via B13."
        )
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    parser.add_argument(
        "--update-session-pack",
        action="store_true",
        dest="update_session_pack",
        help="Run B13 (update_session_pack) at the end of the session.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="Emit telemetry but never call B13.",
    )
    parser.add_argument(
        "--telemetry-path",
        type=Path,
        default=None,
        help="JSONL telemetry file (default: FB_TELEMETRY_PATH or "
        f"{DEFAULT_TELEMETRY_PATH}).",
    )
    parser.add_argument(
        "--session-id", default=None, help="session_id (default: generated uuid4)."
    )
    parser.add_argument(
        "--run-id", default=None, help="run_id (default: generated uuid4)."
    )
    parser.add_argument(
        "--checkpoint",
        default=None,
        help="Checkpoint name (without .md). Required with --update-session-pack.",
    )
    parser.add_argument(
        "--test-count",
        type=int,
        default=None,
        help="Number of passing tests. Required with --update-session-pack.",
    )
    parser.add_argument(
        "--black-clean",
        action="store_true",
        default=True,
        help="black check passed (default: true).",
    )
    parser.add_argument(
        "--black-files",
        type=int,
        default=0,
        help="Number of files checked by black.",
    )
    parser.add_argument(
        "--snapshot",
        action="store_true",
        default=False,
        help="Also git-snapshot the vault after updating session-pack.",
    )
    parser.add_argument(
        "--files-touched",
        action="append",
        default=[],
        help="One bullet line for Files touched (repeatable).",
    )
    parser.add_argument(
        "--open-questions",
        action="append",
        default=[],
        help="One bullet line for Open questions (repeatable).",
    )
    return parser


def run_from_args(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.update_session_pack and not args.dry_run:
        if not args.checkpoint:
            print(
                "error: --checkpoint is required with --update-session-pack "
                "(not needed with --dry-run).",
                file=sys.stderr,
            )
            return 2
        if args.test_count is None:
            print(
                "error: --test-count is required with --update-session-pack "
                "(not needed with --dry-run).",
                file=sys.stderr,
            )
            return 2

    telemetry_path = args.telemetry_path or Path(
        os.environ.get("FB_TELEMETRY_PATH", str(DEFAULT_TELEMETRY_PATH))
    )
    session_id = args.session_id or f"ses_{uuid.uuid4().hex}"
    run_id = args.run_id or f"run_{uuid.uuid4().hex}"

    return run(
        session_id=session_id,
        run_id=run_id,
        vault=resolve_vault_arg(args.vault),
        update_session_pack=args.update_session_pack,
        dry_run=args.dry_run,
        telemetry_path=telemetry_path,
        checkpoint_name=args.checkpoint,
        test_count=args.test_count,
        black_clean=args.black_clean,
        black_files=args.black_files,
        snapshot=args.snapshot,
        files_touched=args.files_touched,
        open_questions=args.open_questions,
    )


if __name__ == "__main__":
    sys.exit(run_from_args())
