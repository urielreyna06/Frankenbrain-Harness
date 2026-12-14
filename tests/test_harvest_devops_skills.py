"""Harvest 2026-10-31: ci-cd-workflows and api-building vault skills."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "vault" / "30_Skills" / "skills"
INDEX = ROOT / "vault" / "30_Skills" / "skills-index.md"
NAMES = ("ci-cd-workflows", "api-building")
ORIGIN_RE = re.compile(r"sickn33/agentic-awesome-skills @ [0-9a-f]{12}")


def _frontmatter(name: str) -> dict[str, str]:
    text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\n")
    block = text.split("\n---\n", 1)[0].splitlines()[1:]
    data: dict[str, str] = {}
    for line in block:
        if ":" in line and not line.startswith((" ", "-")):
            key, value = line.split(":", 1)
            data[key.strip()] = value.strip()
    return data


@pytest.mark.parametrize("name", NAMES)
def test_skill_frontmatter_is_valid(name: str) -> None:
    data = _frontmatter(name)
    assert data["name"] == name
    assert data["description"].startswith("Use when")
    assert ORIGIN_RE.search(data["origin"])
    assert "tags" in data


@pytest.mark.parametrize("name", NAMES)
def test_skill_stays_short(name: str) -> None:
    lines = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8").splitlines()
    assert len(lines) < 90


@pytest.mark.parametrize("name", NAMES)
def test_referenced_templates_exist(name: str) -> None:
    text = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")
    refs = re.findall(r"templates/[\w./-]+", text)
    assert refs, "skill should reference its template"
    for ref in refs:
        assert (SKILLS / name / ref).is_file(), ref


def test_routing_table_mentions_both_skills() -> None:
    text = INDEX.read_text(encoding="utf-8")
    routing = text.split("## Routing", 1)[1].split("\n## ", 1)[0]
    for name in NAMES:
        assert f"`{name}`" in routing


def test_skills_table_lists_both_skills() -> None:
    text = INDEX.read_text(encoding="utf-8")
    table = text.split("| Skill | Fires when |", 1)[1]
    for name in NAMES:
        assert f"| `{name}` |" in table
