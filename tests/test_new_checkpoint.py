"""Tests for src/new_checkpoint.py."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from src.new_checkpoint import build_checkpoint, create_checkpoint

_HEADINGS = (
    "## Done",
    "## Remaining",
    "## Decisions",
    "## What should not be repeated",
    "## Focus",
    "## Next intended block",
    "## Next session start point",
)


def test_build_has_canonical_frontmatter():
    out = build_checkpoint(datetime.date(2026, 6, 1))
    assert out.startswith("---\n")
    assert "type: checkpoint" in out
    assert "tags: [checkpoint, session]" in out


def test_build_default_title_is_dated():
    out = build_checkpoint(datetime.date(2026, 6, 1))
    assert "title: Checkpoint 2026-06-01" in out
    assert "# Checkpoint 2026-06-01" in out


def test_build_custom_title():
    out = build_checkpoint(datetime.date(2026, 6, 1), title="My Block")
    assert "title: My Block" in out


def test_build_has_all_handoff_headings_in_order():
    out = build_checkpoint(datetime.date(2026, 6, 1))
    indexes = [out.index(h) for h in _HEADINGS]
    assert indexes == sorted(indexes)


def test_build_decisions_is_a_pointer_not_a_list():
    out = build_checkpoint(datetime.date(2026, 6, 1))
    assert "[[decision-log]]" in out


def test_build_points_to_handoff_workflow():
    out = build_checkpoint(datetime.date(2026, 6, 1))
    assert "[[spec-handoff]]" in out
    assert "[[session-pack]]" in out


def test_build_is_deterministic():
    date = datetime.date(2026, 6, 1)
    assert build_checkpoint(date) == build_checkpoint(date)


def test_create_lands_in_checkpoints_with_dated_name(tmp_path: Path):
    rel = create_checkpoint(tmp_path, date=datetime.date(2026, 6, 1))
    assert rel == "20_Checkpoints/2026-06-01_session-checkpoint.md"
    body = (tmp_path / rel).read_text(encoding="utf-8")
    assert "## Next session start point" in body


def test_create_defaults_to_today(tmp_path: Path):
    rel = create_checkpoint(tmp_path)
    assert rel.startswith("20_Checkpoints/")
    assert datetime.date.today().isoformat() in rel


def test_create_honours_custom_slug(tmp_path: Path):
    rel = create_checkpoint(tmp_path, slug="My Block", date=datetime.date(2026, 6, 1))
    assert rel == "20_Checkpoints/2026-06-01_my-block.md"


def test_create_no_clobber_then_force(tmp_path: Path):
    create_checkpoint(tmp_path, date=datetime.date(2026, 6, 1))
    with pytest.raises(FileExistsError):
        create_checkpoint(tmp_path, date=datetime.date(2026, 6, 1))
    rel = create_checkpoint(tmp_path, date=datetime.date(2026, 6, 1), force=True)
    assert (tmp_path / rel).exists()


def test_create_empty_slug_raises(tmp_path: Path):
    with pytest.raises(ValueError):
        create_checkpoint(tmp_path, slug="!!!", date=datetime.date(2026, 6, 1))
