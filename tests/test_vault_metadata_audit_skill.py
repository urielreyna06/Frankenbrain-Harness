"""T22: the vault-metadata-audit skill must exist and be well-formed.

T22 (backlog) — "Crear o adaptar una skill sólo ante gap medido": a real case
without coverage, a comparison with skill-creator, RED/GREEN and collisions
evaluated. This test is the RED/GREEN contract for the skill: it asserts the
skill directory exists in the real vault, its frontmatter is valid (name,
description, tags), its description references the real tools it wraps
(frontmatter_schema, vault_links), and its name does not collide with any
existing skill or alias in the capability catalog.
"""

from __future__ import annotations

from pathlib import Path

from src.capability_catalog import build_catalog
from src.frontmatter_schema import parse_frontmatter

VAULT_ROOT = Path(__file__).resolve().parents[1] / "vault"
SKILL_NAME = "vault-metadata-audit"
SKILL_PATH = VAULT_ROOT / "30_Skills" / "skills" / SKILL_NAME / "SKILL.md"

REQUIRED_TOOLS = ("frontmatter_schema", "vault_links")


def test_skill_exists_in_vault() -> None:
    assert SKILL_PATH.is_file(), f"missing {SKILL_PATH.relative_to(VAULT_ROOT)}"


def test_skill_frontmatter_is_valid() -> None:
    text = SKILL_PATH.read_text(encoding="utf-8")
    data, error = parse_frontmatter(text)
    assert error is None, f"frontmatter does not parse: {error}"
    assert data is not None
    assert data.get("name") == SKILL_NAME
    assert isinstance(data.get("description"), str) and data["description"]
    assert isinstance(data.get("tags"), list) and "skill" in data["tags"]


def test_skill_description_references_real_tools() -> None:
    text = SKILL_PATH.read_text(encoding="utf-8")
    for tool in REQUIRED_TOOLS:
        assert tool in text, f"skill must reference {tool}"


def test_skill_name_does_not_collide_with_catalog() -> None:
    catalog = build_catalog(VAULT_ROOT)
    cap = catalog.resolve(SKILL_NAME)
    assert cap is not None, f"{SKILL_NAME} must be discoverable in the catalog"
    assert cap.kind == "skill"
    assert cap.id == SKILL_NAME
    assert cap.path == f"30_Skills/skills/{SKILL_NAME}/SKILL.md"
