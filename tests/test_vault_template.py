"""Tests for templates/vault/ (B19/M5): the public template has the locked
taxonomy and examples, but no personal memory."""

from __future__ import annotations

from pathlib import Path

TEMPLATE = Path(__file__).parents[1] / "templates" / "vault"

LOCKED_TOP_LEVEL = {"00_System", "10_Specs", "20_Checkpoints", "30_Skills"}

PERSONAL_MEMORY = {
    "00_System/backlog.md",
    "00_System/session-pack.md",
    "00_System/project-context.md",
}


def test_template_has_the_locked_taxonomy():
    top_level = {p.name for p in TEMPLATE.iterdir() if p.is_dir()}
    assert LOCKED_TOP_LEVEL <= top_level


def test_every_locked_folder_has_a_readme():
    for folder in LOCKED_TOP_LEVEL:
        assert (
            TEMPLATE / folder / "README.md"
        ).is_file(), f"missing {folder}/README.md"


def test_template_contains_no_personal_memory():
    for relative in PERSONAL_MEMORY:
        assert not (TEMPLATE / relative).exists(), f"personal memory leaked: {relative}"


def test_template_decision_log_is_an_empty_starter():
    text = (TEMPLATE / "00_System/decision-log.md").read_text(encoding="utf-8")
    assert "### " not in text, "personal decisions leaked"


def test_template_has_no_dated_checkpoints():
    checkpoints = list((TEMPLATE / "20_Checkpoints").glob("*.md"))
    assert checkpoints == [TEMPLATE / "20_Checkpoints" / "README.md"]
