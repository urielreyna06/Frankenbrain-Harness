"""Tests for src/new_note.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.new_note import build_note, create_note


def test_build_spec_note_path_and_frontmatter():
    rel, content = build_note("spec", "Vault Search")
    assert rel == "10_Specs/spec-vault-search.md"
    assert "title: Vault Search" in content
    assert "type: spec" in content
    assert "tags: [spec]" in content
    assert content.rstrip().endswith("# Vault Search")


def test_build_impl_note():
    rel, content = build_note("impl", "Note Bridge")
    assert rel == "30_Skills/impl-note-bridge.md"
    assert "type: skill" in content
    assert "tags: [skill, implementation]" in content


def test_build_system_note_has_no_prefix():
    rel, _ = build_note("system", "Decision Log")
    assert rel == "00_System/decision-log.md"


def test_build_unknown_kind_raises():
    with pytest.raises(ValueError):
        build_note("checkpoint", "x")


def test_build_empty_title_raises():
    with pytest.raises(ValueError):
        build_note("spec", "   ")


def test_build_title_only_punctuation_raises():
    with pytest.raises(ValueError):
        build_note("spec", "!!!")


def test_build_has_canonical_frontmatter_keys():
    _, content = build_note("spec", "X")
    for key in ("title:", "type:", "tags:"):
        assert key in content


def test_create_note_writes_expected_path(tmp_path: Path):
    rel = create_note(tmp_path, "spec", "My Feature")
    assert rel == "10_Specs/spec-my-feature.md"
    assert (tmp_path / rel).read_text(encoding="utf-8").startswith("---\n")


def test_create_note_no_clobber_then_force(tmp_path: Path):
    create_note(tmp_path, "spec", "Dup")
    with pytest.raises(FileExistsError):
        create_note(tmp_path, "spec", "Dup")
    rel = create_note(tmp_path, "spec", "Dup", force=True)
    assert (tmp_path / rel).exists()
