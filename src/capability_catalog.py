"""Capability catalog (M07/TD15): one identity for skills, agents and bridges.

``run_skill`` used to validate ``skill_id`` against the ``impl-*`` wikilinks in
``skills-index.md``, while the native ``SKILL.md`` files under
``30_Skills/skills/<name>/`` carry a different identity. Two namespaces, no map
between them. This module is the map: it discovers what actually exists in the
vault (the six skills, the six agents, the ``impl-*`` bridge notes) and resolves
any ID or alias to one capability.

It never invents an installation: skills and agents come only from real files,
bridges come from the real ``skills-index.md`` registry, and an entrypoint is
only claimed when the Python module actually exists in the core repo.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

SKILLS_DIR = "30_Skills/skills"
AGENTS_DIR = "30_Skills/agents"
INDEX_PATH = "30_Skills/skills-index.md"

#: Historical ``impl-*`` aliases for the five skills that moved into the
#: ``SKILL.md`` layer on 2026-08-03. ``run_skill`` historically accepted these
#: IDs; the catalog keeps them resolvable so old records and invocations still
#: work. ``using-vault-bridges`` has no alias: it was always a native skill.
SKILL_ALIASES = {
    "council": ("impl-council",),
    "code-tour": ("impl-code-tour",),
    "iterative-retrieval": ("impl-iterative-retrieval",),
    "ai-regression-testing": ("impl-ai-regression-testing",),
    "strategic-compact": ("impl-strategic-compact",),
}

#: ``impl-*`` bridge note -> primary Python module. The entrypoint is only real
#: if the module exists in the core repo; retired notes map to nothing.
BRIDGE_ENTRYPOINTS = {
    "impl-note-bridge": "read_note",
    "impl-list-notes": "list_notes",
    "impl-vault-structure": "vault_structure",
    "impl-bootstrap-vault": "bootstrap_vault",
    "impl-log-session": "log_session",
    "impl-session-summary": "summarize_session",
    "impl-vault-search": "vault_search",
    "impl-vault-links": "vault_links",
    "impl-new-note": "new_note",
    "impl-new-checkpoint": "new_checkpoint",
    "impl-recent-notes": "recent_notes",
    "impl-update-session-pack": "update_session_pack",
    "impl-run-skill": "run_skill",
    "impl-skill-logger": "skill_logger",
    "impl-skills-install": "skills_install",
    "impl-vault-git-snapshot": "vault_git_snapshot",
}

_IMPL_RE = re.compile(r"\[\[(impl-\S+?)\]\]")


@dataclass(frozen=True)
class Capability:
    """One stable identity for a skill, agent or bridge."""

    id: str
    kind: str  # "skill" | "agent" | "bridge"
    name: str
    description: str
    path: str | None  # vault-relative path, or None when the note is absent
    entrypoint: str | None
    aliases: tuple[str, ...] = ()


def _frontmatter_field(text: str, key: str) -> str:
    if text.startswith("---"):
        for line in text.split("---", 2)[1].splitlines():
            s = line.strip()
            if s.startswith(key + ":"):
                return s.split(":", 1)[1].strip()
    return ""


def _core_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _entrypoint_for(bridge_id: str, core_root: Path) -> str | None:
    module = BRIDGE_ENTRYPOINTS.get(bridge_id)
    if module is None:
        return None
    if (core_root / "src" / f"{module}.py").is_file():
        return f"python -m src.{module}"
    return None


def _discover_skills(vault_root: Path) -> list[Capability]:
    skills_dir = vault_root / SKILLS_DIR
    if not skills_dir.is_dir():
        return []
    result: list[Capability] = []
    for d in sorted(skills_dir.iterdir()):
        if not d.is_dir():
            continue
        skill_file = d / "SKILL.md"
        if not skill_file.is_file():
            continue
        text = skill_file.read_text(encoding="utf-8", errors="replace")
        name = _frontmatter_field(text, "name") or d.name
        description = _frontmatter_field(text, "description")
        result.append(
            Capability(
                id=d.name,
                kind="skill",
                name=name,
                description=description,
                path=f"{SKILLS_DIR}/{d.name}/SKILL.md",
                entrypoint=None,
                aliases=SKILL_ALIASES.get(d.name, ()),
            )
        )
    return result


def _discover_agents(vault_root: Path) -> list[Capability]:
    agents_dir = vault_root / AGENTS_DIR
    if not agents_dir.is_dir():
        return []
    result: list[Capability] = []
    for f in sorted(agents_dir.glob("*.md")):
        text = f.read_text(encoding="utf-8", errors="replace")
        name = _frontmatter_field(text, "name") or f.stem
        description = _frontmatter_field(text, "description")
        result.append(
            Capability(
                id=f.stem,
                kind="agent",
                name=name,
                description=description,
                path=f"{AGENTS_DIR}/{f.name}",
                entrypoint=None,
            )
        )
    return result


def _discover_bridges(vault_root: Path, core_root: Path) -> list[Capability]:
    index_path = vault_root / INDEX_PATH
    if not index_path.is_file():
        return []
    ids = sorted(set(_IMPL_RE.findall(index_path.read_text("utf-8"))))
    result: list[Capability] = []
    for bid in ids:
        note = vault_root / "30_Skills" / f"{bid}.md"
        result.append(
            Capability(
                id=bid,
                kind="bridge",
                name=bid,
                description="",
                path=f"30_Skills/{bid}.md" if note.is_file() else None,
                entrypoint=_entrypoint_for(bid, core_root),
            )
        )
    return result


def discover_capabilities(vault_root: Path) -> list[Capability]:
    """Return every capability that actually exists in *vault_root*."""
    root = Path(vault_root)
    core = _core_root()
    return (
        _discover_skills(root) + _discover_agents(root) + _discover_bridges(root, core)
    )


class Catalog:
    """Index of capabilities by ID and alias."""

    def __init__(self, capabilities: list[Capability]) -> None:
        self._by_id: dict[str, Capability] = {}
        self._by_alias: dict[str, Capability] = {}
        for cap in capabilities:
            self._by_id[cap.id] = cap
            for alias in cap.aliases:
                self._by_alias[alias] = cap

    def resolve(self, capability_id: str) -> Capability | None:
        """Resolve an ID or alias to one capability, or None when unknown."""
        return self._by_id.get(capability_id) or self._by_alias.get(capability_id)

    def skills(self) -> list[Capability]:
        return [c for c in self._by_id.values() if c.kind == "skill"]

    def agents(self) -> list[Capability]:
        return [c for c in self._by_id.values() if c.kind == "agent"]

    def bridges(self) -> list[Capability]:
        return [c for c in self._by_id.values() if c.kind == "bridge"]

    def to_json(self) -> dict:
        """Derived JSON index for fast lookup by ID (M07/TD15)."""
        return {
            "schema_version": "1",
            "capabilities": [
                {
                    "id": c.id,
                    "kind": c.kind,
                    "name": c.name,
                    "description": c.description,
                    "path": c.path,
                    "entrypoint": c.entrypoint,
                    "aliases": list(c.aliases),
                }
                for c in sorted(self._by_id.values(), key=lambda c: c.id)
            ],
        }


def build_catalog(vault_root: Path) -> Catalog:
    """Build a catalog from the vault's real capability files."""
    return Catalog(discover_capabilities(vault_root))


def resolve_capability(catalog: Catalog, capability_id: str) -> Capability | None:
    """Module-level convenience for callers that hold a catalog."""
    return catalog.resolve(capability_id)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build the capability catalog from the vault and write the "
        "derived JSON index."
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output JSON path (default: <vault>/.frankenbrain/capabilities.json).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the catalog summary without writing the index.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.vault is not None:
        vault = args.vault
    else:
        from src.vault_resolve import resolve_vault_arg

        vault = resolve_vault_arg(None)

    catalog = build_catalog(vault)
    data = catalog.to_json()
    skills = len(catalog.skills())
    agents = len(catalog.agents())
    bridges = len(catalog.bridges())

    if args.dry_run:
        print(
            f"Catalog: {skills} skill(s), {agents} agent(s), {bridges} bridge(s) "
            f"under {vault}."
        )
        return 0

    out = args.out or (vault / ".frankenbrain" / "capabilities.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"Wrote {len(data['capabilities'])} capability(ies) to {out} "
        f"({skills} skill, {agents} agent, {bridges} bridge)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
