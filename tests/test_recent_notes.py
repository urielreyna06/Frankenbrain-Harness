"""Tests for src/recent_notes.py."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from src.recent_notes import NoteEntry, list_recent, select_recent


def _entry(path: str, mtime: float) -> NoteEntry:
    return NoteEntry(path=path, mtime=mtime)


def test_select_recent_orders_newest_first():
    entries = [_entry("a.md", 1.0), _entry("b.md", 3.0), _entry("c.md", 2.0)]
    assert [e.path for e in select_recent(entries)] == ["b.md", "c.md", "a.md"]


def test_select_recent_breaks_ties_by_path():
    entries = [_entry("z.md", 5.0), _entry("a.md", 5.0)]
    assert [e.path for e in select_recent(entries)] == ["a.md", "z.md"]


def test_select_recent_respects_limit():
    entries = [_entry(f"{i}.md", float(i)) for i in range(5)]
    assert len(select_recent(entries, limit=2)) == 2


def test_select_recent_fewer_than_limit_returns_all():
    entries = [_entry("a.md", 1.0)]
    assert select_recent(entries, limit=10) == entries


def test_select_recent_limit_zero_raises():
    with pytest.raises(ValueError):
        select_recent([], limit=0)


def test_select_recent_negative_limit_raises():
    with pytest.raises(ValueError):
        select_recent([], limit=-1)


def _touch(path: Path, mtime: float) -> None:
    path.write_text("note", encoding="utf-8")
    os.utime(path, (mtime, mtime))


def test_list_recent_reads_mtimes(tmp_path: Path):
    _touch(tmp_path / "old.md", 100.0)
    _touch(tmp_path / "new.md", 300.0)
    _touch(tmp_path / "mid.md", 200.0)
    assert [e.path for e in list_recent(tmp_path)] == ["new.md", "mid.md", "old.md"]


def test_list_recent_limit(tmp_path: Path):
    _touch(tmp_path / "a.md", 100.0)
    _touch(tmp_path / "b.md", 200.0)
    assert [e.path for e in list_recent(tmp_path, limit=1)] == ["b.md"]


def test_list_recent_ignores_non_markdown(tmp_path: Path):
    _touch(tmp_path / "note.md", 100.0)
    (tmp_path / "data.txt").write_text("x", encoding="utf-8")
    assert [e.path for e in list_recent(tmp_path)] == ["note.md"]


def test_list_recent_folder_filter(tmp_path: Path):
    sub = tmp_path / "10_Specs"
    sub.mkdir()
    _touch(tmp_path / "root.md", 100.0)
    _touch(sub / "spec.md", 200.0)
    result = list_recent(tmp_path, folder="10_Specs")
    assert [e.path for e in result] == ["10_Specs/spec.md"]


def test_list_recent_missing_folder_returns_empty(tmp_path: Path):
    assert list_recent(tmp_path, folder="20_Checkpoints") == []


def test_list_recent_path_escape_raises(tmp_path: Path):
    with pytest.raises(ValueError):
        list_recent(tmp_path, folder="../escape")
