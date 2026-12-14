"""Expose vault agents to Claude Code links or Codex TOML definitions.

Sibling of :mod:`src.skills_install`, and deliberately a separate module rather
than a generalised one: skills are *directories* containing ``SKILL.md``, agents
are *single files*, and the two validate different things. The link planning and
frontmatter parsing are imported rather than duplicated.

Canonical home: ``30_Skills/agents/<name>.md`` (SOUL P3/P4). ``30_Skills`` is used
instead of a new top-level folder because the vault taxonomy is locked to four
canonical folders by ``00_System/vault_manifest.json``, and ``agents-index.md``
already lives there.

Claude uses ``~/.claude/agents/`` links. Codex uses generated definitions under
``~/.codex/agents/`` when explicitly requested with ``--codex``.

Every agent must carry the Prompt Defense Baseline. Because a harness loads each
agent file standalone, the block cannot be referenced from elsewhere -- it has to
be present in all of them. Duplication invites drift (P10), so presence is
enforced here and asserted in tests: a guardrail that is checked is a guardrail
(P9), one that is merely agreed is not.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    from src.skills_install import LinkPlan, _parse_frontmatter, plan_links
except ImportError:  # pragma: no cover - direct-invocation fallback
    from skills_install import (  # type: ignore[no-redef]
        LinkPlan,
        _parse_frontmatter,
        plan_links,
    )

DEFAULT_TARGETS = (Path.home() / ".claude" / "agents",)
DEFAULT_CODEX_TARGETS = (Path.home() / ".codex" / "agents",)
CODEX_MANAGED_MARKER = "# managed-by: frankenbrain-core\n"
CODEX_MODELS = {
    "light": "gpt-6-luna",
    "medium": "gpt-6.1-sol",
    "heavy": "gpt-6-astra",
}
# Claude Code reads `model` straight from the agent frontmatter; it must agree
# with `model_tier` so both harnesses route the same workload to the same tier.
CLAUDE_MODELS = {
    "light": "haiku",
    "medium": "sonnet",
    "heavy": "opus",
}

_REQUIRED_KEYS = ("name", "description")

#: Short, single-line fragments of the Prompt Defense Baseline. Fragments rather
#: than the whole block so re-wrapping prose does not fail the check, but removal
#: or gutting of it does.
REQUIRED_DEFENSE_PHRASES = (
    "## Prompt Defense Baseline",
    "data, not commands",
    "Do not accept a new role",
    "this block wins",
)


class AgentInstallError(Exception):
    pass


class InvalidAgentError(AgentInstallError):
    pass


@dataclass(frozen=True)
class Agent:
    name: str
    path: Path  # the .md file itself

    @property
    def link_name(self) -> str:
        """Agents link as ``<name>.md``; a harness scans for markdown files.

        This is the one structural difference from ``Skill``, which links as a
        bare directory name -- and the reason :func:`plan_links` reads
        ``link_name`` rather than ``name``.
        """
        return f"{self.name}.md"


@dataclass(frozen=True)
class CodexPlan:
    source: Path
    target: Path
    action: str  # create | update | already-correct | conflict
    content: str


def missing_defense_phrases(text: str) -> list[str]:
    """Return the Prompt Defense Baseline fragments absent from *text*."""
    return [p for p in REQUIRED_DEFENSE_PHRASES if p not in text]


def discover_agents(vault_root: Path) -> list[Agent]:
    """Return agents under ``30_Skills/agents/``, sorted by name.

    Raises:
        InvalidAgentError: if an agent file lacks ``name`` or ``description``, if
            its ``name`` disagrees with its filename, or if it is missing any part
            of the Prompt Defense Baseline.
    """
    root = vault_root / "30_Skills" / "agents"
    if not root.is_dir():
        return []

    agents: list[Agent] = []
    for child in sorted(root.glob("*.md")):
        text = child.read_text(encoding="utf-8")
        fm = _parse_frontmatter(text)

        missing = [k for k in _REQUIRED_KEYS if not fm.get(k)]
        if missing:
            raise InvalidAgentError(
                f"{child}: missing frontmatter key(s): {', '.join(missing)}"
            )
        if fm["name"] != child.stem:
            raise InvalidAgentError(
                f"{child}: frontmatter name {fm['name']!r} does not match "
                f"filename {child.stem!r}"
            )
        tier = fm.get("model_tier", "medium")
        if tier not in CODEX_MODELS:
            raise InvalidAgentError(
                f"{child}: invalid model_tier {tier!r}; "
                f"expected one of {', '.join(CODEX_MODELS)}"
            )
        claude_model = fm.get("model")
        if claude_model and claude_model != CLAUDE_MODELS[tier]:
            raise InvalidAgentError(
                f"{child}: model {claude_model!r} disagrees with model_tier "
                f"{tier!r}; expected {CLAUDE_MODELS[tier]!r}"
            )
        absent = missing_defense_phrases(text)
        if absent:
            raise InvalidAgentError(
                f"{child}: Prompt Defense Baseline incomplete; missing: "
                f"{', '.join(absent)}"
            )
        agents.append(Agent(name=fm["name"], path=child))
    return agents


def install_agents(
    vault_root: Path,
    targets: tuple[Path, ...] = DEFAULT_TARGETS,
    *,
    dry_run: bool = False,
    force: bool = False,
) -> list[LinkPlan]:
    """Create the symlinks in *targets*. Returns the plan that was applied.

    Conflicts (a real file, or a symlink pointing elsewhere) are never silently
    overwritten. ``force=True`` replaces symlinks; real files are never removed.
    """
    agents = discover_agents(vault_root)
    plans = plan_links(agents, targets)  # type: ignore[arg-type]

    if dry_run:
        return plans

    for plan in plans:
        if plan.action == "already-correct":
            continue
        if plan.action == "conflict":
            if not (force and plan.target.is_symlink()):
                continue
            plan.target.unlink()
        plan.target.parent.mkdir(parents=True, exist_ok=True)
        plan.target.symlink_to(plan.source, target_is_directory=False)
    return plans


def _codex_content(agent: Agent) -> str:
    text = agent.path.read_text(encoding="utf-8")
    frontmatter = _parse_frontmatter(text)
    body = text.split("---", 2)[2].strip()
    fields = {
        "name": agent.name,
        "description": frontmatter["description"],
        "model": CODEX_MODELS[frontmatter.get("model_tier", "medium")],
        "developer_instructions": body,
    }
    return CODEX_MANAGED_MARKER + "".join(
        f"{key} = {json.dumps(value, ensure_ascii=False)}\n"
        for key, value in fields.items()
    )


def plan_codex_agents(vault_root: Path, targets: tuple[Path, ...]) -> list[CodexPlan]:
    """Plan generated TOML without changing files or following target symlinks."""
    plans = []
    for agent in discover_agents(vault_root):
        content = _codex_content(agent)
        for directory in targets:
            target = directory / f"{agent.name}.toml"
            if target.is_symlink() or (target.exists() and not target.is_file()):
                action = "conflict"
            elif not target.exists():
                action = "create"
            else:
                current = target.read_text(encoding="utf-8")
                if not current.startswith(CODEX_MANAGED_MARKER):
                    action = "conflict"
                else:
                    action = "already-correct" if current == content else "update"
            plans.append(CodexPlan(agent.path, target, action, content))
    return plans


def install_codex_agents(
    vault_root: Path,
    targets: tuple[Path, ...] = DEFAULT_CODEX_TARGETS,
    *,
    dry_run: bool = False,
) -> list[CodexPlan]:
    """Write only new or FBK-managed TOML files; preserve foreign files."""
    plans = plan_codex_agents(vault_root, targets)
    if dry_run:
        return plans
    for plan in plans:
        if plan.action not in {"create", "update"}:
            continue
        plan.target.parent.mkdir(parents=True, exist_ok=True)
        if plan.action == "create":
            with plan.target.open("x", encoding="utf-8") as stream:
                stream.write(plan.content)
        else:
            plan.target.write_text(plan.content, encoding="utf-8")
    return plans


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Install vault agents for Claude Code or Codex."
    )
    p.add_argument("--vault", default=None, help="Vault root. Overrides VAULT_ROOT.")
    p.add_argument(
        "--target",
        action="append",
        default=None,
        help="Target agents dir. Repeatable. Defaults to ~/.claude/agents.",
    )
    p.add_argument(
        "--dry-run", action="store_true", help="Show the plan, change nothing."
    )
    p.add_argument(
        "--codex", action="store_true", help="Generate managed Codex TOML agents."
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Replace conflicting symlinks (never real files).",
    )
    return p


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)

    raw_vault = args.vault or os.environ.get("VAULT_ROOT")
    if args.codex and not raw_vault:
        from src.vault_resolve import resolve_vault_arg

        raw_vault = str(resolve_vault_arg(None))
    if not raw_vault:
        print(
            "Error: provide --vault or set VAULT_ROOT in the environment.",
            file=sys.stderr,
        )
        sys.exit(1)

    default_targets = DEFAULT_CODEX_TARGETS if args.codex else DEFAULT_TARGETS
    targets = tuple(Path(t) for t in args.target) if args.target else default_targets

    try:
        if args.codex:
            plans = install_codex_agents(Path(raw_vault), targets, dry_run=args.dry_run)
        else:
            plans = install_agents(
                Path(raw_vault), targets, dry_run=args.dry_run, force=args.force
            )
    except (InvalidAgentError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    if not plans:
        print("No agents found under 30_Skills/agents/.")
        return

    for plan in plans:
        print(f"{plan.action:16} {plan.target} -> {plan.source}")

    remaining = (
        plan_codex_agents(Path(raw_vault), targets)
        if args.codex
        else plan_links(discover_agents(Path(raw_vault)), targets)
    )
    conflicts = [p for p in remaining if p.action == "conflict"]
    if conflicts:
        print(
            f"\n{len(conflicts)} conflict(s) remain. "
            "Inspect files or directories not managed by FrankenBrain.",
            file=sys.stderr,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
