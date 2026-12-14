"""Operational instructions must not point at the retired vault location.

The vault moved into the monorepo (`vault/`). Commands, agents, skills and
hooks that still named `/mnt/a/Obsidian/LLM_Workspace` would read or write the
retired vault while every bridge uses the canonical one. Comments that record
history are allowed; instructions are not.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parents[1]
LEGACY = "LLM_Workspace"

INSTRUCTION_FILES = sorted(
    path
    for path in [
        *REPO_ROOT.glob(".claude/commands/*.md"),
        *REPO_ROOT.glob(".claude/hooks/*.sh"),
        *REPO_ROOT.glob("hooks/*"),
        *REPO_ROOT.glob("bin/*"),
        *REPO_ROOT.glob("vault/30_Skills/agents/*.md"),
        *REPO_ROOT.glob("vault/30_Skills/skills/*/SKILL.md"),
        *REPO_ROOT.glob("vault/30_Skills/skills/*/*.sh"),
    ]
    # hooks/ holds a Python module, so __pycache__ can appear beside it.
    if path.is_file()
)


def _instruction_lines(path: Path) -> list[tuple[int, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    is_shell = path.suffix in {".sh", ""} and lines and lines[0].startswith("#!")
    return [
        (number, line)
        for number, line in enumerate(lines, start=1)
        if not (is_shell and line.lstrip().startswith("#"))
    ]


def test_the_scan_covers_the_workflow_commands():
    names = {p.name for p in INSTRUCTION_FILES}
    assert {"resume.md", "checkpoint.md", "handoff.md", "log-skill-use.sh"} <= names


@pytest.mark.parametrize(
    "path", INSTRUCTION_FILES, ids=lambda p: str(p.relative_to(REPO_ROOT))
)
def test_no_instruction_names_the_retired_vault(path):
    offending = [
        f"{n}: {line}" for n, line in _instruction_lines(path) if LEGACY in line
    ]
    assert offending == []
