"""U-KSP-01: Kaizen Task Spec Generator.

Generates a Markdown task SPEC/plan skeleton using the standard Frankenbrain
structure (Boundary, Contract, Decision log, Failure modes, Test strategy,
Resource budget, Links). Unit notes land in the core repo (default ``docs/units/``),
never in the vault.

Failure modes (SPEC U-KSP-01):
- F1 output-dir not creatable -> stderr + exit 1, no file written.
- F2 target file already exists -> FileExistsError, exit 1, content untouched.
- F3 missing --id/--title -> argparse exits 2.
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

#: Where unit notes land. Not ``docs/specs`` -- the vault's ``10_Specs/`` is the
#: single authoritative spec store, and a second directory called "specs" claims
#: an authority this one does not have. These U-*.md files are ephemeral unit
#: notes, not durable contracts (FB-SPEC-01). One module owns this constant;
#: ``kaizen_unit_entrypoint`` imports it rather than restating it.
DEFAULT_OUTPUT_DIR = Path("docs/units")

SECTIONS = (
    "Boundary",
    "Contract",
    "Decision log",
    "Failure modes",
    "Test strategy",
    "Resource budget",
    "Links",
)


def _slugify(title: str) -> str:
    """Return an ASCII kebab-case slug for *title*.

    Non-ASCII letters are folded (NFKD) or dropped; every run of non-alphanumeric
    characters becomes a single ``-``, trimmed at both ends.
    """
    folded = (
        unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    )
    return re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")


def _build_spec_content(
    task_id: str, title: str, area: str | None, date_str: str
) -> str:
    tags = ", ".join(t for t in ("spec", "plan", area) if t)
    lines = [
        "---",
        f'title: "{task_id} — {title}"',
        "type: spec",
        f"tags: [{tags}]",
        "---",
        "",
        f"# {task_id} — {title}",
        "",
        f"> Generado por `kaizen_task_spec_generator` el {date_str}. "
        "Completar cada sección antes de implementar.",
        "",
        f"- **ID:** `{task_id}`",
        f"- **Título:** {title}",
        f"- **Área:** {area or 'n/a'}",
        f"- **Fecha:** {date_str}",
        "",
        "## 1. Boundary (Input/Output tipado)",
        "",
        "- Entradas: ...",
        "- Salidas: ...",
        "- Archivos a tocar: ...",
        "- Archivos a NO tocar: ...",
        "",
        "## 2. Contract (pre/post/invariantes)",
        "",
        "- **Pre:** ...",
        "- **Post:** ...",
        "- **Invariantes:** ...",
        "",
        "## 3. Decision log",
        "",
        "- (sin decisiones aún; derivar al decision-log del vault cuando existan)",
        "",
        "## 4. Failure modes (≥3) + recovery",
        "",
        "- **F1:** ... → recovery: ...",
        "- **F2:** ... → recovery: ...",
        "- **F3:** ... → recovery: ...",
        "",
        "## 5. Test strategy",
        "",
        "- Tests RED/GREEN + comando de verificación exacto.",
        "",
        "## 6. Resource budget",
        "",
        "- Costo/límite estimado de la unidad.",
        "",
        "## 7. Links / contexto",
        "",
        "- ...",
        "",
    ]
    return "\n".join(lines)


def generate_spec(
    task_id: str,
    title: str,
    area: str | None,
    output_dir: Path,
    *,
    dry_run: bool = False,
    now: datetime | None = None,
) -> Path | None:
    """Generate one task SPEC and return its path.

    Returns the planned path even under *dry_run* (where nothing is written).
    Raises :class:`FileExistsError` when the target already exists and
    *dry_run* is False.
    """
    date_str = (now or datetime.now()).date().isoformat()
    filename = f"{task_id}_{_slugify(title)}.md"
    path = Path(output_dir) / filename

    if dry_run:
        return path

    output_dir.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"Spec already exists: {path}")

    content = _build_spec_content(task_id, title, area, date_str)
    path.write_text(content, encoding="utf-8")
    return path


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Generate a Kaizen task SPEC/plan skeleton in the core repo."
    )
    parser.add_argument("--id", required=True, help="Task ID, e.g. U-KSR-01.")
    parser.add_argument("--title", required=True, help="Short task title.")
    parser.add_argument(
        "--area", default=None, help="Scope area, e.g. telemetry, bridges, docs."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"Output directory (default: {DEFAULT_OUTPUT_DIR}).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned path and preview without writing anything.",
    )
    return parser


def run_from_args(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        path = generate_spec(
            args.id,
            args.title,
            args.area,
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
        print(f"dry-run: would create {path}")
    else:
        print(f"created: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(run_from_args())
