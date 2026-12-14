"""Validate delegated-agent output before it is persisted (B21).

Reuses ``frontmatter_schema.validate_note`` for schema checks and adds the
delegation-specific gates: ``kind`` used instead of ``type``, type mismatch and
missing citations. Output is written only when valid, atomically.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from src.frontmatter_schema import parse_frontmatter, validate_note

_CITATION = re.compile(r"[\w./-]+\.\w+:\d+|\[\[[^\]\n]+\]\]")


@dataclass(frozen=True)
class Verdict:
    ok: bool
    errors: tuple[str, ...]
    attempt: int


def validate_output(
    text: str, doc_type: str, require_citations: bool, attempt: int = 1
) -> Verdict:
    errors: list[str] = []
    data, parse_error = parse_frontmatter(text)
    if data is None:
        errors.append(
            f"parse_error: {parse_error}" if parse_error else "no_frontmatter"
        )
    else:
        if "kind" in data and "type" not in data:
            errors.append("kind_instead_of_type")
        elif data.get("type") != doc_type:
            errors.append("type_mismatch")
        issue, _ = validate_note("delegated-output.md", text)
        if issue is not None and not (
            issue.kind == "unknown_type" and "kind_instead_of_type" in errors
        ):
            errors.append(f"{issue.kind}: {issue.detail}")
    if require_citations and not _CITATION.search(text):
        errors.append("missing_citations")
    return Verdict(ok=not errors, errors=tuple(errors), attempt=attempt)


def persist_if_valid(
    text: str,
    dest: Path,
    doc_type: str,
    require_citations: bool,
    attempt: int = 1,
) -> Verdict:
    verdict = validate_output(text, doc_type, require_citations, attempt)
    if not verdict.ok:
        return verdict
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, dest)
    return verdict
