"""T25: one manual command that composes the existing instruments into a review.

The instruments already answer the questions -- status says whether the setup is
healthy, session_report says what the sessions did, vault_links says whether the
notes hang together, usage_report says which skills fired, lesson_memory says
what was learned. Running five commands and holding the results in your head is
the same failure ``status`` was built to kill. This module composes them into a
single report that carries units, evidence, and next actions.

It is a *manual* command on purpose (B5): no cron, no unattended agent. The
point of the weekly review is that a human reads it and decides. Nothing here
writes, installs, or repairs -- diagnosis only, like ``status``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from src.lesson_memory import load_store, render as render_lessons
from src.session_report import render as render_sessions
from src.session_report import scan as scan_sessions
from src.status import collect_checks, format_report
from src.usage_report import scan_usage_log
from src.vault_links import audit_vault, stale_pointer


def _next_actions(
    vault: Path,
    *,
    checks: Sequence,
    audit,
    pointer: tuple[str | None, list[str]],
) -> list[str]:
    """Derive what to do next from the instruments' own verdicts.

    Every action traces to a number or a named thing the instruments reported --
    a failing check's remedy, a broken link, a checkpoint the pack does not point
    at. No action is invented here.
    """
    actions: list[str] = []

    for check in checks:
        if not check.ok:
            remedy = check.remedy or "investigate manually"
            actions.append(f"[{check.name}] {check.detail} -> {remedy}")

    for note, targets in audit.broken.items():
        for target in targets:
            actions.append(f"[vault-links] {note} links to missing [[{target}]]")

    pointed, later = pointer
    if pointed is not None and later:
        actions.append(
            f"[session-pack] points at [[{pointed}]] but {len(later)} newer "
            f"checkpoint(s) exist: {', '.join(later)}"
        )

    return actions


def compose(
    *,
    transcripts: Path,
    vault: Path,
    usage_log: Path,
    lesson_store: Path,
    top: int = 8,
) -> str:
    """Compose the weekly review report from the existing instruments."""
    checks = collect_checks(vault=str(vault))
    sessions = scan_sessions(transcripts)
    audit = audit_vault(vault)
    pointer = stale_pointer(vault)
    usage = scan_usage_log(usage_log)
    store = load_store(lesson_store)

    lines: list[str] = [
        "REVISION SEMANAL (T25) -- manual, no automatizado",
        "",
        "== ESTADO ==",
        format_report(checks),
        "",
        "== SESIONES ==",
        render_sessions(sessions, top=top),
        "",
        "== VAULT ==",
        (
            f"{len(audit.broken)} broken link(s) across {audit.notes_audited} "
            f"note(s) audited ({audit.notes_loaded} loaded)."
        ),
        "",
        "== USO ==",
        _render_usage(usage),
        "",
        "== LECCIONES ==",
        render_lessons(store),
        "",
        "== PROXIMAS ACCIONES ==",
    ]

    actions = _next_actions(vault, checks=checks, audit=audit, pointer=pointer)
    if actions:
        lines.extend(f"- {action}" for action in actions)
    else:
        lines.append("- none: every instrument reports clean")

    return "\n".join(lines)


def _render_usage(usage) -> str:
    ranked = usage.ranked()
    if not ranked:
        return f"No skill invocations found in {usage.files_scanned} file(s)."
    top = ", ".join(f"{name} ({count})" for name, count in ranked[:5])
    return (
        f"{usage.files_scanned} file(s) scanned; top skill(s): {top}. "
        f"{len(ranked)} distinct skill(s) fired."
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compose the T25 manual weekly review from the existing instruments."
    )
    parser.add_argument("--transcripts", type=Path, required=True)
    parser.add_argument("--vault", type=Path, required=True)
    parser.add_argument("--usage-log", type=Path, required=True)
    parser.add_argument("--lesson-store", type=Path, required=True)
    parser.add_argument("--top", type=int, default=8)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    report = compose(
        transcripts=args.transcripts,
        vault=args.vault,
        usage_log=args.usage_log,
        lesson_store=args.lesson_store,
        top=args.top,
    )
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
