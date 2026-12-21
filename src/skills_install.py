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
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path

try:
    import _winapi
except ImportError:  # pragma: no cover - non-Windows
    _winapi = None  # type: ignore[assignment]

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
    link_kind: str = field(default="symlink", compare=False)
    # "symlink" | "junction" | "" (conflict with a real file/directory)


def _is_junction(path: Path) -> bool:
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is None:
        return False
    try:
        return bool(isjunction(path))
    except OSError:
        return False


def _is_link(path: Path) -> bool:
    """True for a symlink or a Windows directory junction."""
    return path.is_symlink() or _is_junction(path)


def _existing_link_kind(path: Path) -> str:
    if _is_junction(path):
        return "junction"
    if path.is_symlink():
        return "symlink"
    return ""


def _remove_link(path: Path) -> None:
    """Remove a symlink or junction without touching its target.

    Callers must check :func:`_is_link` first: a real directory is never
    passed here, so ``rmdir`` on a junction cannot delete real content.
    """
    if _is_junction(path) and not path.is_symlink():
        try:
            path.rmdir()
            return
        except OSError:
            pass
    path.unlink()


def _symlinks_available() -> bool:
    """Probe directory-symlink creation in a temp dir (Windows only)."""
    if os.name != "nt":
        return True
    try:
        with tempfile.TemporaryDirectory(prefix="fbk-symlink-probe-") as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            link = root / "link"
            link.symlink_to(source, target_is_directory=True)
            link.unlink()
    except OSError:
        return False
    return True


def _create_link(source: Path, target: Path) -> str:
    """Create a directory link; fall back to a junction on WinError 1314.

    Returns the kind actually created (``"symlink"`` or ``"junction"``).
    """
    try:
        target.symlink_to(source, target_is_directory=True)
        return "symlink"
    except OSError as error:
        if getattr(error, "winerror", None) != 1314:
            raise
        if _winapi is None or not source.is_dir():
            raise
        _winapi.CreateJunction(str(source), str(target))
        return "junction"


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
    symlinks_available: bool | None = None
    for target_root in targets:
        for skill in skills:
            link = target_root / skill.link_name
            if _is_link(link):
                action = (
                    "already-correct"
                    if os.path.normcase(os.path.realpath(link))
                    == os.path.normcase(os.path.realpath(skill.path))
                    else "conflict"
                )
                kind = _existing_link_kind(link)
            elif link.exists():
                action = "conflict"
                kind = ""
            else:
                action = "create"
                if symlinks_available is None:
                    symlinks_available = _symlinks_available()
                kind = (
                    "junction"
                    if not symlinks_available and skill.path.is_dir()
                    else "symlink"
                )
            plans.append(
                LinkPlan(source=skill.path, target=link, action=action, link_kind=kind)
            )
    return plans


def install_skills(
    vault_root: Path,
    targets: tuple[Path, ...] = DEFAULT_TARGETS,
    *,
    dry_run: bool = False,
    force: bool = False,
) -> list[LinkPlan]:
    """Create the links in *targets*. Returns the plan that was applied.

    On Windows a directory that cannot be symlinked (WinError 1314) is linked
    with a directory junction instead, which needs no privilege.

    Conflicts (a real directory, or a link pointing elsewhere) are never
    silently overwritten -- that would destroy skills this bridge does not own.
    Pass ``force=True`` to replace links; real directories are never removed.
    """
    skills = discover_skills(vault_root)
    plans = plan_links(skills, targets)

    if dry_run:
        return plans

    applied: list[LinkPlan] = []
    for plan in plans:
        if plan.action == "already-correct":
            applied.append(plan)
            continue
        if plan.action == "conflict":
            if not (force and _is_link(plan.target)):
                applied.append(plan)
                continue
            _remove_link(plan.target)
        plan.target.parent.mkdir(parents=True, exist_ok=True)
        kind = _create_link(plan.source, plan.target)
        applied.append(replace(plan, link_kind=kind))
    return applied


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
        help="Replace conflicting symlinks or junctions (never real dirs).",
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
        if args.dry_run and plan.action == "create":
            print(f"would create {plan.link_kind} {plan.target} -> {plan.source}")
        elif plan.action == "create":
            print(f"create {plan.link_kind} {plan.target} -> {plan.source}")
        elif plan.link_kind:
            print(f"{plan.action} ({plan.link_kind}) {plan.target} -> {plan.source}")
        else:
            print(f"{plan.action:16} {plan.target} -> {plan.source}")

    remaining = plan_links(discover_skills(Path(raw_vault)), targets)
    conflicts = [p for p in remaining if p.action == "conflict"]
    if conflicts:
        print(
            f"\n{len(conflicts)} conflict(s) remain. "
            "Use --force for symlinks or junctions; inspect real files or directories.",
            file=sys.stderr,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
