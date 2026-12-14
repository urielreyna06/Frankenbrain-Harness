"""Tests for src/capability_catalog.py -- one identity for skills, agents and
bridges (M07/TD15). The catalog discovers what actually exists in the vault and
resolves any ID or alias to one capability; it never invents an installation.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.capability_catalog import (
    SKILL_ALIASES,
    build_catalog,
    discover_capabilities,
    main,
    resolve_capability,
)

SKILLS = [
    "using-vault-bridges",
    "council",
    "code-tour",
    "iterative-retrieval",
    "ai-regression-testing",
    "strategic-compact",
]
AGENTS = ["coder", "debugger", "doc-drift", "mentor", "planner", "python-reviewer"]


def _make_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    for name in SKILLS:
        d = vault / "30_Skills" / "skills" / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Use when {name}\n---\n\n# {name}\n",
            encoding="utf-8",
        )
    agents_dir = vault / "30_Skills" / "agents"
    agents_dir.mkdir(parents=True)
    for name in AGENTS:
        (agents_dir / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: Use PROACTIVELY for {name}\n---\n\n# {name}\n",
            encoding="utf-8",
        )
    index_dir = vault / "30_Skills"
    (index_dir / "skills-index.md").write_text(
        "# Skills Index\n\n## Skill Bridges\n"
        "- Note bridge — [[impl-note-bridge]]\n"
        "- List notes — [[impl-list-notes]]\n"
        "- Skill run — [[impl-run-skill]]\n"
        "- Retired — [[impl-skill-evaluator]]\n",
        encoding="utf-8",
    )
    for bridge in ("impl-note-bridge", "impl-list-notes", "impl-run-skill"):
        (index_dir / f"{bridge}.md").write_text(
            f"---\ntitle: {bridge}\ntype: skill\n---\n\n# {bridge}\n",
            encoding="utf-8",
        )
    return vault


class TestDiscover:
    def test_discovers_six_skills(self, tmp_path: Path) -> None:
        caps = discover_capabilities(_make_vault(tmp_path))
        skills = [c for c in caps if c.kind == "skill"]
        assert {c.id for c in skills} == set(SKILLS)

    def test_discovers_six_agents(self, tmp_path: Path) -> None:
        caps = discover_capabilities(_make_vault(tmp_path))
        agents = [c for c in caps if c.kind == "agent"]
        assert {c.id for c in agents} == set(AGENTS)

    def test_discovers_bridges_from_index(self, tmp_path: Path) -> None:
        caps = discover_capabilities(_make_vault(tmp_path))
        bridges = {c.id for c in caps if c.kind == "bridge"}
        assert {"impl-note-bridge", "impl-list-notes", "impl-run-skill"} <= bridges

    def test_skill_has_impl_alias(self, tmp_path: Path) -> None:
        caps = discover_capabilities(_make_vault(tmp_path))
        council = next(c for c in caps if c.id == "council")
        assert "impl-council" in council.aliases

    def test_empty_vault_yields_empty_catalog(self, tmp_path: Path) -> None:
        assert discover_capabilities(tmp_path / "empty") == []


class TestResolve:
    def test_resolves_native_skill(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        cap = catalog.resolve("council")
        assert cap is not None
        assert cap.kind == "skill"

    def test_resolves_impl_alias_to_native_skill(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        cap = catalog.resolve("impl-council")
        assert cap is not None
        assert cap.id == "council"
        assert cap.kind == "skill"

    def test_resolves_bridge(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        cap = catalog.resolve("impl-note-bridge")
        assert cap is not None
        assert cap.kind == "bridge"

    def test_resolves_agent(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        cap = catalog.resolve("coder")
        assert cap is not None
        assert cap.kind == "agent"

    def test_unknown_id_returns_none(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        assert catalog.resolve("no-such-capability") is None

    def test_module_level_resolve(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        assert resolve_capability(catalog, "impl-council").id == "council"


class TestEntrypoints:
    def test_bridge_entrypoint_resolves_to_module(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        cap = catalog.resolve("impl-note-bridge")
        assert cap.entrypoint == "python -m src.read_note"

    def test_retired_bridge_has_no_entrypoint(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        cap = catalog.resolve("impl-skill-evaluator")
        assert cap is not None
        assert cap.entrypoint is None

    def test_skill_has_no_entrypoint(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        cap = catalog.resolve("council")
        assert cap.entrypoint is None


class TestJson:
    def test_to_json_lists_all_capabilities(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        data = catalog.to_json()
        assert data["schema_version"] == "1"
        ids = {c["id"] for c in data["capabilities"]}
        assert set(SKILLS) <= ids
        assert set(AGENTS) <= ids
        assert "impl-note-bridge" in ids

    def test_to_json_resolves_aliases(self, tmp_path: Path) -> None:
        catalog = build_catalog(_make_vault(tmp_path))
        data = catalog.to_json()
        by_id = {c["id"]: c for c in data["capabilities"]}
        assert "impl-council" in by_id["council"]["aliases"]


def test_skill_aliases_cover_the_five_moved_skills() -> None:
    assert set(SKILL_ALIASES) == {
        "council",
        "code-tour",
        "iterative-retrieval",
        "ai-regression-testing",
        "strategic-compact",
    }


class TestCli:
    def test_writes_derived_json_index(self, tmp_path: Path, capsys) -> None:
        vault = _make_vault(tmp_path)
        out = tmp_path / "capabilities.json"
        assert main(["--vault", str(vault), "--out", str(out)]) == 0
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["schema_version"] == "1"
        ids = {c["id"] for c in data["capabilities"]}
        assert set(SKILLS) <= ids
        assert set(AGENTS) <= ids
        assert "impl-note-bridge" in ids
        captured = capsys.readouterr().out
        assert "6 skill" in captured
        assert "6 agent" in captured

    def test_dry_run_prints_summary_without_writing(
        self, tmp_path: Path, capsys
    ) -> None:
        vault = _make_vault(tmp_path)
        assert main(["--vault", str(vault), "--dry-run"]) == 0
        captured = capsys.readouterr().out
        assert "6 skill(s), 6 agent(s)" in captured
        assert not (vault / ".frankenbrain" / "capabilities.json").exists()
