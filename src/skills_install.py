"""Expose vault skills to agent harnesses by symlinking them into runtime paths.

The vault is the canonical home for skills (SOUL P3/P4): ``30_Skills/skills/<name>/
SKILL.md``. Harnesses each scan their own directory, so this bridge links the
vault's skills outward rather than copying them -- a copy would drift, and drift
is a bug (SOUL P10).

Target paths, per harness:

===========================  =========================================
``~/.claude/skills/``        Claude Code
``~/.agents/skills/``        Codex, Copilot CLI, Gemini CLI (shared alias)
===========================  =========================================

Discovered via superpowers' ``writing-skills``; the cross-runtime alias is
documented in its reference files.

Pure core (:func:`discover_skills`, :func:`plan_links`) is filesystem-reading and
side-effect free. :func:`install_skills` is the thin IO shell.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    from src.frontmatter import parse_frontmatter
except ImportError:  # pragma: no cover - direct-invocation fallback
    from frontmatter import parse_frontmatter  # type: ignore[no-redef]

DEFAULT_TARGETS = (
    Path.home() / ".claude" / "skills",
    Path.home() / ".agents" / "skills",
)

_REQUIRED_KEYS = ("name", "description")


class SkillInstallError(Exception):
    pass


class InvalidSkillError(SkillInstallError):
    pass


@dataclass(frozen=True)
class Skill:
    name: str
    path: Path  # the directory containing SKILL.md

    @property
    def link_name(self) -> str:
        """Filename of the symlink in a target directory.

        A skill links as a bare directory name. Agents link as ``<name>.md``
        (see :mod:`src.agents_install`), which is why :func:`plan_links` reads
        this instead of ``name``.
        """
        return self.name


@dataclass(frozen=True)
class LinkPlan:
    source: Path
    target: Path
    action: str  # "create" | "already-correct" | "conflict"


def _parse_frontmatter(text: str) -> dict[str, str]:
    return parse_frontmatter(text, raw=True)[0]


def discover_skills(vault_root: Path) -> list[Skill]:
    """Return skills under ``30_Skills/skills/``, sorted by name.

    Raises:
        InvalidSkillError: if a SKILL.md lacks ``name`` or ``description``, or if
            its ``name`` disagrees with its directory name.
    """
    root = vault_root / "30_Skills" / "skills"
    if not root.is_dir():
        return []

    skills: list[Skill] = []
    for child in sorted(root.iterdir()):
        manifest = child / "SKILL.md"
        if not child.is_dir() or not manifest.is_file():
            continue
        fm = _parse_frontmatter(manifest.read_text(encoding="utf-8"))
        missing = [k for k in _REQUIRED_KEYS if not fm.get(k)]
        if missing:
            raise InvalidSkillError(
                f"{manifest}: missing frontmatter key(s): {', '.join(missing)}"
            )
        if fm["name"] != child.name:
            raise InvalidSkillError(
                f"{manifest}: frontmatter name {fm['name']!r} does not match "
                f"directory {child.name!r}"
            )
        skills.append(Skill(name=fm["name"], path=child))
    return skills


def plan_links(skills: list[Skill], targets: tuple[Path, ...]) -> list[LinkPlan]:
    """Compute what would change. Pure: reads the filesystem, writes nothing."""
    plans: list[LinkPlan] = []
    for target_root in targets:
        for skill in skills:
            link = target_root / skill.link_name
            if link.is_symlink():
                action = (
                    "already-correct"
                    if os.path.realpath(link) == os.path.realpath(skill.path)
                    else "conflict"
                )
            elif link.exists():
                action = "conflict"
            else:
                action = "create"
            plans.append(LinkPlan(source=skill.path, target=link, action=action))
    return plans


def install_skills(
    vault_root: Path,
    targets: tuple[Path, ...] = DEFAULT_TARGETS,
    *,
    dry_run: bool = False,
    force: bool = False,
) -> list[LinkPlan]:
    """Create the symlinks in *targets*. Returns the plan that was applied.

    Conflicts (a real directory, or a symlink pointing elsewhere) are never
    silently overwritten -- that would destroy skills this bridge does not own.
    Pass ``force=True`` to replace symlinks; real directories are never removed.
    """
    skills = discover_skills(vault_root)
    plans = plan_links(skills, targets)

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
        plan.target.symlink_to(plan.source, target_is_directory=True)
    return plans


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Symlink vault skills into agent harness skill directories."
    )
    p.add_argument("--vault", default=None, help="Vault root. Overrides VAULT_ROOT.")
    p.add_argument(
        "--target",
        action="append",
        default=None,
        help="Target skills dir. Repeatable. Defaults to Claude Code + ~/.agents.",
    )
    p.add_argument(
        "--dry-run", action="store_true", help="Show the plan, change nothing."
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Replace conflicting symlinks (never dirs).",
    )
    return p


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)

    raw_vault = args.vault or os.environ.get("VAULT_ROOT")
    if not raw_vault:
        print(
            "Error: provide --vault or set VAULT_ROOT in the environment.",
            file=sys.stderr,
        )
        sys.exit(1)

    targets = tuple(Path(t) for t in args.target) if args.target else DEFAULT_TARGETS

    try:
        plans = install_skills(
            Path(raw_vault), targets, dry_run=args.dry_run, force=args.force
        )
    except InvalidSkillError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except OSError as error:
        if getattr(error, "winerror", None) != 1314:
            raise
        print(
            "WinError 1314: para crear enlaces activa el Modo Desarrollador "
            "de Windows o ejecuta PowerShell como Administrador.",
            file=sys.stderr,
        )
        raise SystemExit(1) from error

    if not plans:
        print("No skills found under 30_Skills/skills/.")
        return

    for plan in plans:
        print(f"{plan.action:16} {plan.target} -> {plan.source}")

    remaining = plan_links(discover_skills(Path(raw_vault)), targets)
    conflicts = [p for p in remaining if p.action == "conflict"]
    if conflicts:
        print(
            f"\n{len(conflicts)} conflict(s) remain. "
            "Use --force for symlinks; inspect real files or directories.",
            file=sys.stderr,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
