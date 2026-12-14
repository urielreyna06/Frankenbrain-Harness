"""Capture one skill usage into the vault: validate -> resolve criteria -> log.

Judgment was retired on 2026-08-03 (see vault ``decision-log``). Scoring and
improvement proposals used to live here via ``skill_evaluator`` and
``skill_improver``; both were four-keyword heuristics producing noise that
resembled signal. They are replaced by:

- **Authoring-time quality**: superpowers' ``writing-skills`` methodology --
  watch a subagent fail without the skill, then write the skill. Not code.
- **Runtime quality**: deferred to the eval harness, which needs real usage
  data first.

Both replacements consume *history*. This module is the substrate that
produces it, so it survives the retirement in narrowed form: it validates the
skill exists, resolves its evaluation criteria from the vault, and appends one
JSONL line. It no longer scores, reports, or proposes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from src.capability_catalog import build_catalog
from src.skill_logger import log_skill_usage


class SkillLoopError(Exception):
    pass


class SkillNotFoundError(SkillLoopError):
    pass


class LogWriteError(SkillLoopError):
    pass


@dataclass
class SkillResult:
    skill_id: str
    output_text: str
    criteria: str | None
    log_path: Path


def _resolve_criteria(path: Path) -> str | None:
    if not path.is_file():
        return None
    text = path.read_text("utf-8")
    if text.startswith("---"):
        for line in text.split("---", 2)[1].splitlines():
            s = line.strip()
            if s.startswith("evaluation_criteria:"):
                return s.split(":", 1)[1].strip()
    m = re.search(r"## Evaluation criteria\s*\n(.+?)(?=\n## |\Z)", text, re.DOTALL)
    return m.group(1).strip() if m else None


def run_skill(
    skill_id: str,
    input_text: str,
    output_text: str,
    vault_root: Path,
    *,
    result: str = "success",
    context: str | None = None,
    session_id: str | None = None,
) -> SkillResult:
    """Validate *skill_id*, resolve its criteria, append one usage event.

    ``result``, ``context`` and ``session_id`` are pass-through to
    ``log_skill_usage``. They are not decorative: pattern extraction learns
    from failures, so a history that can only record ``"success"`` teaches
    nothing; and a known session id lets readers dedup against transcripts
    instead of counting the run twice.

    M07/TD15: *skill_id* is validated against the capability catalog, which
    accepts the native ``SKILL.md`` identity, the historical ``impl-*`` aliases
    of the moved skills, and the ``impl-*`` bridge IDs from ``skills-index.md``.
    """
    if not skill_id:
        raise ValueError("skill_id must be non-empty")

    index_path = vault_root / "30_Skills" / "skills-index.md"
    if not index_path.exists():
        raise FileNotFoundError(f"skills-index.md not found at {index_path}")

    catalog = build_catalog(vault_root)
    capability = catalog.resolve(skill_id)
    if capability is None or capability.kind not in ("skill", "bridge"):
        raise SkillNotFoundError(f"Skill '{skill_id}' not in the capability catalog")

    criteria = (
        _resolve_criteria(vault_root / capability.path)
        if capability.path is not None
        else None
    )

    log_path = vault_root / "30_Skills" / "usage.jsonl"
    try:
        log_skill_usage(
            skill=skill_id,
            input=input_text,
            output=output_text,
            context=context,
            result=result,
            session_id=session_id,
            log_path=log_path,
        )
    except OSError as e:
        raise LogWriteError(
            f"Failed to write usage log for skill '{skill_id}': {e}"
        ) from e

    return SkillResult(
        skill_id=skill_id,
        output_text=output_text,
        criteria=criteria,
        log_path=log_path,
    )
