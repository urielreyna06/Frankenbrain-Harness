"""Validate vault note frontmatter against per-type schemas (read-only).

T15 (consolidate documentation, metadata and views): this module defines the
frontmatter schema per document type, parses every note's frontmatter, and
reports parse failures, schema violations and derived counters. It never
writes or rewrites notes.

Checkpoints with unparseable frontmatter are catalogued as immutable history
(see ``CATALOGUED_PARSE_FAILURES`` and the T15 evidence note) and are reported
as catalogued, not as new failures. The scan blocks only on new parse failures
and on schema violations inside the four canonical folders.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

try:
    from src.frontmatter import split_frontmatter
except ImportError:  # pragma: no cover - direct-invocation fallback
    from frontmatter import split_frontmatter  # type: ignore[no-redef]

CANONICAL_FOLDERS: tuple[str, ...] = (
    "00_System",
    "10_Specs",
    "20_Checkpoints",
    "30_Skills",
)

# Required frontmatter keys per document type. Native skill/agent contracts
# (30_Skills/skills/<id>/SKILL.md, 30_Skills/agents/<id>.md) use ``name`` and
# ``description`` instead of ``title``/``type``; the audit explicitly forbids
# demanding ``title`` from them by analogy with a spec.
REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    "spec": ("title", "type", "tags"),
    "checkpoint": ("title", "type", "tags"),
    "impl": ("title", "type", "tags"),
    "skill": ("title", "type", "tags"),
    "system": ("title", "type", "tags"),
    "pack": ("title", "type", "tags"),
    "context": ("title", "type", "tags"),
    "inventory": ("title", "type", "tags"),
    "study-guide": ("title", "type", "tags"),
    "native": ("name", "description", "tags"),
}

# The five checkpoints whose frontmatter does not parse (colon in an unquoted
# ``title``). They are immutable history: catalogued in the T15 evidence note
# (10_Specs/arquitectura/2026-09-13-t15-schemas-metadata-vistas.md), never
# rewritten. Any other parse failure is a new, blocking problem.
CATALOGUED_PARSE_FAILURES: frozenset[str] = frozenset(
    {
        "20_Checkpoints/2026-08-05c-cross-harness-handoff-staleness-guard.md",
        "20_Checkpoints/2026-08-13_agent-usage-evidence.md",
        "20_Checkpoints/2026-08-13_session-resume-evaluation.md",
        "20_Checkpoints/2026-08-14_scheduler-content-correctness.md",
        "20_Checkpoints/2026-08-15_fase3-content-pattern-diagnostic.md",
    }
)

# Optional ``verifiedAt`` (ISO date) on live catalogs: older than this many days
# is reported as a warning only, never as a failure (harvest IP-6).
VERIFIED_FRESHNESS_DAYS = 90

_SKIP_DIRS = frozenset(
    {".git", ".obsidian", ".claudian", ".frankenbrain", "node_modules"}
)


@dataclass(frozen=True)
class Issue:
    """One frontmatter problem found in a note."""

    path: str
    kind: str  # "parse_error" | "missing_key" | "unknown_type"
    detail: str
    catalogued: bool = False

    def __str__(self) -> str:
        prefix = "catalogued: " if self.catalogued else ""
        return f"{self.path}: {prefix}{self.kind}: {self.detail}"


@dataclass(frozen=True)
class ScanReport:
    """Outcome of a read-only scan of a vault."""

    notes: int
    with_frontmatter: int
    no_frontmatter: int
    parse_failures: tuple[Issue, ...]
    schema_violations: tuple[Issue, ...]
    type_counts: dict[str, int] = field(default_factory=dict)
    blocking: bool = False


def parse_frontmatter(text: str) -> tuple[dict | None, str | None]:
    """Return ``(data, error)`` for the frontmatter block of *text*.

    ``data`` is ``None`` when there is no frontmatter block or when it does not
    parse. ``error`` is ``None`` when there is no block or the block parses.
    """
    parts = split_frontmatter(text)
    if parts is None:
        return None, None
    try:
        import yaml  # noqa: PLC0415 -- lazy import keeps the module importable without PyYAML

        # Leading newline keeps YAML error line numbers file-accurate.
        data = yaml.safe_load("\n" + parts[0])
    except Exception as exc:  # noqa: BLE001 -- any YAML error is a parse failure
        return None, str(exc)
    if not isinstance(data, dict):
        return None, "frontmatter is not a mapping"
    return data, None


def required_keys(doc_type: str) -> tuple[str, ...]:
    """Return the required frontmatter keys for *doc_type*."""
    return REQUIRED_KEYS[doc_type]


def classify(data: dict) -> str:
    """Return the document type of *data*.

    A ``type`` field wins. Without it, a ``name`` field marks a native
    skill/agent contract. Without either, the type is unknown.
    """
    doc_type = data.get("type")
    if isinstance(doc_type, str) and doc_type:
        return doc_type
    if isinstance(data.get("name"), str) and data["name"]:
        return "native"
    return "unknown"


def validate_note(relative_path: str, text: str) -> tuple[Issue | None, str | None]:
    """Validate one note. Returns ``(issue, doc_type)``.

    ``issue`` is ``None`` when the note is valid or has no frontmatter.
    ``doc_type`` is ``None`` when there is no frontmatter.
    """
    data, error = parse_frontmatter(text)
    if data is None:
        if error is not None:
            catalogued = relative_path in CATALOGUED_PARSE_FAILURES
            return (
                Issue(relative_path, "parse_error", error, catalogued=catalogued),
                None,
            )
        return None, None

    doc_type = classify(data)
    if doc_type == "unknown":
        return (
            Issue(
                relative_path,
                "unknown_type",
                "no 'type' or 'name' field to classify the note",
            ),
            doc_type,
        )
    if doc_type not in REQUIRED_KEYS:
        return (
            Issue(relative_path, "unknown_type", f"unrecognized type: {doc_type}"),
            doc_type,
        )

    missing = [key for key in REQUIRED_KEYS[doc_type] if key not in data]
    if missing:
        return (
            Issue(
                relative_path,
                "missing_key",
                f"{doc_type}: missing {', '.join(missing)}",
            ),
            doc_type,
        )
    return None, doc_type


def _iter_notes(root: Path):
    for path in sorted(root.rglob("*.md")):
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        yield path


def scan_vault(root: Path) -> ScanReport:
    """Read-only scan of every Markdown note under *root*."""
    notes = 0
    with_frontmatter = 0
    no_frontmatter = 0
    parse_failures: list[Issue] = []
    schema_violations: list[Issue] = []
    type_counts: dict[str, int] = {}

    for path in _iter_notes(root):
        notes += 1
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        issue, doc_type = validate_note(relative, text)
        if issue is None:
            if doc_type is None:
                no_frontmatter += 1
            else:
                with_frontmatter += 1
                type_counts[doc_type] = type_counts.get(doc_type, 0) + 1
            continue

        if issue.kind == "parse_error":
            parse_failures.append(issue)
        else:
            schema_violations.append(issue)
            if doc_type is not None:
                type_counts[doc_type] = type_counts.get(doc_type, 0) + 1

    blocking = any(not issue.catalogued for issue in parse_failures) or any(
        issue.path.startswith(f"{folder}/")
        for folder in CANONICAL_FOLDERS
        for issue in schema_violations
    )

    return ScanReport(
        notes=notes,
        with_frontmatter=with_frontmatter,
        no_frontmatter=no_frontmatter,
        parse_failures=tuple(parse_failures),
        schema_violations=tuple(schema_violations),
        type_counts=type_counts,
        blocking=blocking,
    )


def stale_verified(
    root: Path, today: date, max_days: int = VERIFIED_FRESHNESS_DAYS
) -> list[tuple[str, int]]:
    """Return ``(path, age_days)`` for notes whose ``verifiedAt`` is too old.

    Notes without ``verifiedAt`` (or with an unreadable value) are ignored; this
    is an advisory check and never affects the exit status.
    """
    stale: list[tuple[str, int]] = []
    for path in _iter_notes(root):
        data, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
        value = data.get("verifiedAt") if data else None
        if isinstance(value, datetime):
            value = value.date()
        elif isinstance(value, str):
            try:
                value = date.fromisoformat(value.strip())
            except ValueError:
                continue
        if not isinstance(value, date):
            continue
        age = (today - value).days
        if age > max_days:
            stale.append((path.relative_to(root).as_posix(), age))
    return stale


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Validate vault note frontmatter against per-type schemas "
            "(read-only; never writes notes)."
        )
    )
    parser.add_argument("--vault", required=True, help="Path to the vault root.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    report = scan_vault(Path(args.vault))

    counts = ", ".join(
        f"{doc_type}={count}" for doc_type, count in sorted(report.type_counts.items())
    )
    print(
        f"frontmatter-schema: {report.notes} note(s) scanned, "
        f"{report.with_frontmatter} with frontmatter, "
        f"{report.no_frontmatter} without."
    )
    print(f"  type counts: {counts or 'none'}")
    print(
        f"  parse failures: {len(report.parse_failures)} "
        f"({sum(1 for i in report.parse_failures if i.catalogued)} catalogued, "
        f"{sum(1 for i in report.parse_failures if not i.catalogued)} new)"
    )
    for issue in report.parse_failures:
        print(f"    {issue}")
    print(f"  schema violations: {len(report.schema_violations)}")
    for issue in report.schema_violations:
        print(f"    {issue}")
    for relative, age in stale_verified(Path(args.vault), date.today()):
        print(
            f"  warning: {relative}: verifiedAt is {age} days old "
            f"(> {VERIFIED_FRESHNESS_DAYS}); re-verify the catalog"
        )

    return 0 if not report.blocking else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
