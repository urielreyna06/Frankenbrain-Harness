"""Tests for src/list_notes.py."""

from __future__ import annotations

import pytest
from pathlib import Path

from src.list_notes import list_notes, main

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_vault(tmp_path: Path) -> Path:
    """Return a fake vault with a known file tree."""
    vault = tmp_path / "vault"
    vault.mkdir()

    (vault / "Agents").mkdir()
    (vault / "Agents" / "agent_one.md").write_text("# Agent One")
    (vault / "Agents" / "agent_two.md").write_text("# Agent Two")
    (vault / "Agents" / "nested").mkdir()
    (vault / "Agents" / "nested" / "deep.md").write_text("# Deep")

    (vault / "Skills").mkdir()
    (vault / "Skills" / "skill_a.md").write_text("# Skill A")

    (vault / "note.md").write_text("# Root note")
    (vault / "config.json").write_text("{}")

    return vault


# ---------------------------------------------------------------------------
# Core function tests
# ---------------------------------------------------------------------------


def test_returns_all_md_under_subfolder(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    result = list_notes(vault, "Agents")
    assert result == [
        "Agents/agent_one.md",
        "Agents/agent_two.md",
        "Agents/nested/deep.md",
    ]


def test_shallow_glob_excludes_nested(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    result = list_notes(vault, "Agents", glob_pattern="*.md")
    assert result == ["Agents/agent_one.md", "Agents/agent_two.md"]


def test_non_md_files_excluded_by_default_glob(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    result = list_notes(vault, ".")
    assert all(p.endswith(".md") for p in result)
    assert not any("config.json" in p for p in result)


def test_root_subfolder_lists_entire_vault(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    result = list_notes(vault, ".")
    assert "note.md" in result
    assert "Agents/agent_one.md" in result
    assert "Skills/skill_a.md" in result


def test_returns_sorted_paths(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    result = list_notes(vault, ".")
    assert result == sorted(result)


def test_returns_vault_relative_paths(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    result = list_notes(vault, "Agents")
    assert all(not Path(p).is_absolute() for p in result)
    assert all(p.startswith("Agents/") for p in result)


def test_empty_subfolder_returns_empty_list(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    (vault / "Empty").mkdir()
    result = list_notes(vault, "Empty")
    assert result == []


def test_path_escape_raises_value_error(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    with pytest.raises(ValueError, match="Path escape detected"):
        list_notes(vault, "../outside")


def test_nonexistent_subfolder_raises_file_not_found(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    with pytest.raises(FileNotFoundError):
        list_notes(vault, "DoesNotExist")


def test_subfolder_is_file_raises_not_a_directory(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    with pytest.raises(NotADirectoryError):
        list_notes(vault, "note.md")


# ---------------------------------------------------------------------------
# CLI tests
# ---------------------------------------------------------------------------


def test_cli_prints_paths(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    vault = _make_vault(tmp_path)
    main(["Agents", "--vault", str(vault)])
    out = capsys.readouterr().out.strip().splitlines()
    assert out == [
        "Agents/agent_one.md",
        "Agents/agent_two.md",
        "Agents/nested/deep.md",
    ]


def test_cli_path_escape_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    vault = _make_vault(tmp_path)
    with pytest.raises(SystemExit) as exc_info:
        main(["../outside", "--vault", str(vault)])
    assert exc_info.value.code == 1
    assert "Error:" in capsys.readouterr().err


def test_cli_nonexistent_subfolder_exits_nonzero(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    vault = _make_vault(tmp_path)
    with pytest.raises(SystemExit) as exc_info:
        main(["NoSuchFolder", "--vault", str(vault)])
    assert exc_info.value.code == 1


def test_windows_relative_paths_are_serialized_as_posix(tmp_path, monkeypatch):
    """Exercise Windows path rendering even when the host runs POSIX."""
    from pathlib import PureWindowsPath
    from unittest.mock import Mock

    note = Mock()
    note.relative_to.return_value = PureWindowsPath("20_Checkpoints/T19.md")
    subfolder = Mock()
    subfolder.glob.return_value = [note]
    monkeypatch.setattr("src.list_notes._resolve_note", lambda *args: subfolder)

    assert list_notes(tmp_path) == ["20_Checkpoints/T19.md"]
