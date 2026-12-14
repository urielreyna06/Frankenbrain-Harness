"""High-level flows: the interface an operator or an agent actually calls.

Each flow joins the two halves of the architecture -- it reads the vault
through the existing bridges, and sends what it read to the model chain that
:mod:`routes` assigns to the task.

**Flows read the vault. Flows never write it.** Returning text and leaving the
writing to ``write_note`` and its siblings is what keeps the vault with exactly
one authoritative writer (SOUL P3), and it is asserted in the tests rather than
left as a convention.

Usage::

    python -m src.mi_orquestador.flows revisar-spec 10_Specs/spec-run-skill.md
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:  # pragma: no cover - import shim matching the rest of ``src``
    from src._vault import DEFAULT_VAULT
    from src.mi_orquestador.client import complete
    from src.mi_orquestador.errors import OrquestadorError
    from src.mi_orquestador.routes import TaskKind
    from src.mi_orquestador.sessions import SessionRecorder
    from src.read_note import read_note
except ImportError:  # pragma: no cover
    from _vault import DEFAULT_VAULT  # type: ignore[no-redef]
    from mi_orquestador.client import complete  # type: ignore[no-redef]
    from mi_orquestador.errors import OrquestadorError  # type: ignore[no-redef]
    from mi_orquestador.routes import TaskKind  # type: ignore[no-redef]
    from mi_orquestador.sessions import SessionRecorder  # type: ignore[no-redef]
    from read_note import read_note  # type: ignore[no-redef]

_REVIEW_SYSTEM = (
    "Sos un revisor tecnico de especificaciones. Buscas inconsistencias, "
    "lagunas, contradicciones y supuestos no declarados. Sos concreto y "
    "directo: citas la parte del texto que falla y decis por que. No elogias. "
    "Si la spec esta bien, lo decis en una linea en vez de inventar problemas."
)


def revisar_spec(
    note_path: str,
    *,
    vault: Path | None = None,
    client=None,
    recorder=None,
    guard=None,
) -> str:
    """Read a vault note and return a model's review of it.

    The note is read **before** anything is sent, so a wrong path fails without
    spending a free-tier request.
    """
    root = Path(vault) if vault else DEFAULT_VAULT
    content = read_note(root, note_path)

    prompt = (
        f"Revisa la siguiente especificacion, ubicada en `{note_path}`.\n\n"
        f"---\n{content}\n---"
    )
    result = complete(
        prompt,
        TaskKind.REVISION,
        system=_REVIEW_SYSTEM,
        client=client,
        recorder=recorder,
        guard=guard,
    )
    return result.text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="High-level mi_orquestador flows.")
    # Global, not per-subcommand: every flow reads the vault, so the root is a
    # concern of the tool rather than of any one flow.
    parser.add_argument("--vault", default=None, help="Vault root override.")
    sub = parser.add_subparsers(dest="flow", required=True)

    review = sub.add_parser("revisar-spec", help="Review a vault note.")
    review.add_argument("note_path", help="Path relative to the vault root.")

    args = parser.parse_args(argv)

    recorder = SessionRecorder()
    try:
        text = revisar_spec(
            args.note_path,
            vault=Path(args.vault) if args.vault else None,
            recorder=recorder,
        )
    except FileNotFoundError as exc:
        print(f"note not found: {exc}", file=sys.stderr)
        return 2
    except OrquestadorError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(text)
    print(f"\n--- session {recorder.session_id} | {recorder.totals}", file=sys.stderr)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
