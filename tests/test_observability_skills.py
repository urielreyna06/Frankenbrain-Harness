"""Structure tests for the observability skills and agents (study doc, 2026-10-31).

These are *structural* contracts: the files load, the safety and dual-mode
sections exist, every support file a skill mentions exists, and the investigator
agent cannot write. They do not (and cannot) prove a skill triggers well or that
a DQL/KQL template is correct against real data.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from src.agents_install import discover_agents
from src.frontmatter_schema import parse_frontmatter
from src.skills_install import discover_skills

REPO_ROOT = Path(__file__).parents[1]
VAULT = REPO_ROOT / "vault"
SKILLS_DIR = VAULT / "30_Skills" / "skills"
AGENTS_DIR = VAULT / "30_Skills" / "agents"
STUDY_DOC = REPO_ROOT / "docs" / "estudio-observabilidad.md"

OBSERVABILITY_SKILLS = (
    "observability-context-setup",
    "incident-triage",
    "symptom-router",
    "dql-kql-translator",
    "cors-health-checklist",
    "config-drift-auditor",
    "release-validation",
    "slo-alert-designer",
    "latency-rca",
    "telemetry-review",
    "observability-study",
)
OBSERVABILITY_AGENTS = ("incident-investigator", "study-coach")

#: (human label, fragment that must appear in the section) for the five rules.
SAFETY_RULES = (
    ("read-only by default", "Solo lectura por defecto"),
    ("nothing against production unannounced", "producción"),
    ("secrets masked", "secretos"),
    ("evidence and confidence", "confianza"),
    ("everything logged with time", "bitácora"),
)
CONTEXT_EXEMPT = ("observability-context-setup", "observability-study")
MAX_SKILL_LINES = 130
SUPPORT_DIRS = ("templates", "examples", "queries", "reference")
SUPPORT_REF = re.compile(r"`((?:%s)/[\w./-]+)`" % "|".join(SUPPORT_DIRS))


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _frontmatter(path: Path) -> dict:
    data, error = parse_frontmatter(_read(path))
    assert error is None, f"{path}: frontmatter parse error: {error}"
    assert data is not None, f"{path}: no frontmatter"
    return data


def _body(path: Path) -> str:
    return _read(path).split("---", 2)[2]


def _section(body: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", body, re.S | re.M)
    assert match, f"missing section: ## {heading}"
    return match.group(1)


def _tools(path: Path) -> set[str]:
    raw = str(_frontmatter(path).get("tools", ""))
    return {t.strip() for t in raw.strip("[]").split(",") if t.strip()}


# --- the study doc is the declared source of truth ---------------------------


def test_study_doc_is_in_the_repo():
    assert STUDY_DOC.is_file()


# --- skills ------------------------------------------------------------------


@pytest.mark.parametrize("name", OBSERVABILITY_SKILLS)
class TestSkill:
    def test_directory_and_manifest_exist(self, name: str) -> None:
        assert (SKILLS_DIR / name / "SKILL.md").is_file()

    def test_frontmatter_name_matches_directory(self, name: str) -> None:
        assert _frontmatter(SKILLS_DIR / name / "SKILL.md")["name"] == name

    def test_description_is_trigger_shaped(self, name: str) -> None:
        description = _frontmatter(SKILLS_DIR / name / "SKILL.md")["description"]
        assert description.startswith("Use when ")
        assert len(description) <= 1000

    def test_frontmatter_carries_provenance_and_tags(self, name: str) -> None:
        fm = _frontmatter(SKILLS_DIR / name / "SKILL.md")
        assert fm["origin"].startswith("estudio-observabilidad")
        assert "skill" in fm["tags"]

    def test_safety_rules_section_has_all_five_rules(self, name: str) -> None:
        section = _section(_body(SKILLS_DIR / name / "SKILL.md"), "Reglas de seguridad")
        for label, fragment in SAFETY_RULES:
            assert fragment in section, f"{name}: safety rule missing ({label})"

    def test_dual_mode_section_names_both_triggers(self, name: str) -> None:
        section = _section(_body(SKILLS_DIR / name / "SKILL.md"), "Modo dual")
        assert "explícame" in section
        assert "modo didáctico" in section

    def test_reads_the_shared_context_file(self, name: str) -> None:
        if name in CONTEXT_EXEMPT:
            pytest.skip("creates the file / studies the doc, not the environment")
        assert "observability-context.md" in _read(SKILLS_DIR / name / "SKILL.md")

    def test_stays_short(self, name: str) -> None:
        lines = _read(SKILLS_DIR / name / "SKILL.md").count("\n") + 1
        assert lines <= MAX_SKILL_LINES

    def test_every_referenced_support_file_exists(self, name: str) -> None:
        skill_dir = SKILLS_DIR / name
        for ref in SUPPORT_REF.findall(_read(skill_dir / "SKILL.md")):
            assert (skill_dir / ref).is_file(), f"{name}: missing support file {ref}"

    def test_no_orphan_support_files(self, name: str) -> None:
        skill_dir = SKILLS_DIR / name
        referenced = set(SUPPORT_REF.findall(_read(skill_dir / "SKILL.md")))
        on_disk = {
            p.relative_to(skill_dir).as_posix()
            for sub in SUPPORT_DIRS
            if (skill_dir / sub).is_dir()
            for p in (skill_dir / sub).rglob("*")
            if p.is_file()
        }
        assert (
            on_disk <= referenced
        ), f"{name}: unreferenced {sorted(on_disk - referenced)}"


def test_skill_names_are_unique_across_the_vault():
    names = [s.name for s in discover_skills(VAULT)]
    assert len(names) == len(set(names))
    for name in OBSERVABILITY_SKILLS:
        assert names.count(name) == 1


def test_no_observability_skill_shadows_an_agent():
    agent_names = {a.name for a in discover_agents(VAULT)}
    assert agent_names.isdisjoint(OBSERVABILITY_SKILLS)


def test_composed_skills_are_named_not_duplicated():
    """Composition: the work skills point at the skills they build on."""
    triage = _read(SKILLS_DIR / "incident-triage" / "SKILL.md")
    assert "engineering:incident-response" in triage
    assert "product-management:stakeholder-update" in triage
    release = _read(SKILLS_DIR / "release-validation" / "SKILL.md")
    assert "engineering:deploy-checklist" in release
    assert "ecc:canary-watch" in release
    assert "ecc:latency-critical-systems" in _read(
        SKILLS_DIR / "latency-rca" / "SKILL.md"
    )


# --- translator honesty --------------------------------------------------------


def test_translator_declares_what_it_has_not_verified():
    text = _read(SKILLS_DIR / "dql-kql-translator" / "SKILL.md")
    assert "pendiente de verificar" in text
    assert "no validad" in text  # "no validadas" / "no validado"
    fields = _read(SKILLS_DIR / "dql-kql-translator" / "reference" / "campos.md")
    assert "request.is_failed" in fields and "deprecated" in fields
    assert "nanosegundos" in fields


def test_slo_designer_never_invents_thresholds():
    assert "a definir por el equipo" in _read(
        SKILLS_DIR / "slo-alert-designer" / "SKILL.md"
    )


def test_health_builder_requires_approval_before_code():
    text = _read(SKILLS_DIR / "cors-health-checklist" / "SKILL.md")
    assert "aprobación" in text and "/health/deep" in text


def test_release_validation_never_executes_rollback():
    text = _read(SKILLS_DIR / "release-validation" / "SKILL.md")
    assert "no ejecuta" in text.lower() or "nunca ejecuta" in text.lower()


# --- agents ----------------------------------------------------------------------


@pytest.mark.parametrize("name", OBSERVABILITY_AGENTS)
class TestAgent:
    def test_file_loads_through_the_installer(self, name: str) -> None:
        assert name in {a.name for a in discover_agents(VAULT)}

    def test_frontmatter_has_name_and_description(self, name: str) -> None:
        fm = _frontmatter(AGENTS_DIR / f"{name}.md")
        assert fm["name"] == name
        assert fm["description"].startswith("Use ")

    def test_is_registered_in_the_plugin_manifest(self, name: str) -> None:
        manifest = json.loads(_read(REPO_ROOT / ".claude-plugin" / "plugin.json"))
        assert f"./vault/30_Skills/agents/{name}.md" in manifest["agents"]

    def test_carries_the_safety_rules(self, name: str) -> None:
        body = _body(AGENTS_DIR / f"{name}.md")
        section = _section(body, "Reglas de seguridad")
        for label, fragment in SAFETY_RULES:
            assert fragment in section, f"{name}: safety rule missing ({label})"


def test_incident_investigator_cannot_write():
    tools = _tools(AGENTS_DIR / "incident-investigator.md")
    assert tools, "an explicit tools allowlist is required"
    assert tools.isdisjoint({"Edit", "Write", "NotebookEdit", "MultiEdit"})


def test_incident_investigator_ends_with_stakeholder_update_and_postmortem():
    body = _body(AGENTS_DIR / "incident-investigator.md")
    assert "stakeholder-update" in body
    assert "postmortem" in body.lower()


def test_study_coach_reads_the_weak_topics_log():
    assert "temas débiles" in _read(AGENTS_DIR / "study-coach.md")


def test_every_observability_skill_is_routed_in_the_index():
    index = _read(VAULT / "30_Skills" / "skills-index.md")
    for name in OBSERVABILITY_SKILLS:
        assert f"`{name}`" in index, f"{name} missing from skills-index"
    assert "Production incident" in index
