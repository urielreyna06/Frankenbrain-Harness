"""Tests for src/write_note.py — all use tmp_path, no vault dependency."""

from __future__ import annotations

import pytest
from pathlib import Path

from src.read_note import read_note
from src.write_note import _resolve_note, write_note

# ---------------------------------------------------------------------------
# _resolve_note
# ---------------------------------------------------------------------------


def test_resolve_note_returns_absolute_path(tmp_path: Path) -> None:
    result = _resolve_note(tmp_path, "Agents/note.md")
    assert result == tmp_path / "Agents" / "note.md"


def test_resolve_note_blocks_path_escape(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Path escape detected"):
        _resolve_note(tmp_path, "../../../etc/passwd")


def test_resolve_note_blocks_absolute_path_outside_vault(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Path escape detected"):
        _resolve_note(tmp_path, "/etc/passwd")


# ---------------------------------------------------------------------------
# write_note
# ---------------------------------------------------------------------------


def test_write_note_creates_file(tmp_path: Path) -> None:
    path = write_note(tmp_path, "note.md", "# Hello\n\nContent.")
    assert path.exists()
    assert path.read_text(encoding="utf-8") == "# Hello\n\nContent."


@pytest.mark.parametrize(
    "family",
    [
        ".obsidian",
        ".claude",
        ".claudian",
        ".copilot",
        ".opencode",
        ".smart-env",
        "Claude_Sessions",
        ".frankenbrain",
    ],
)
@pytest.mark.parametrize("variant", ["original", "uppercase", "windows"])
def test_write_note_rejects_plugin_families(
    tmp_path: Path, family: str, variant: str
) -> None:
    if variant == "windows" and Path("a\\b").parts != ("a", "b"):
        pytest.skip("The host path resolver does not normalize Windows separators")
    folder = family.upper() if variant == "uppercase" else family
    separator = "\\" if variant == "windows" else "/"
    relative_path = f"{folder}{separator}x.md"

    with pytest.raises(ValueError, match="plugin directory"):
        write_note(tmp_path, relative_path, "blocked")

    assert not (tmp_path / folder / "x.md").exists()
    assert not (tmp_path / folder).exists()


def test_write_note_rejects_plugin_overwrite_even_with_force(tmp_path: Path) -> None:
    target = tmp_path / ".obsidian" / "x.md"
    target.parent.mkdir()
    target.write_text("original", encoding="utf-8")

    with pytest.raises(ValueError, match="plugin directory"):
        write_note(tmp_path, ".obsidian/x.md", "replacement", force=True)

    assert target.read_text(encoding="utf-8") == "original"


@pytest.mark.parametrize("relative_path", ["10_Specs/x.md", "10_Specs/.obsidian/x.md"])
def test_write_note_allows_normal_notes(tmp_path: Path, relative_path: str) -> None:
    path = write_note(tmp_path, relative_path, "normal note")

    assert path == tmp_path / relative_path
    assert path.read_text(encoding="utf-8") == "normal note"


def test_write_note_returns_resolved_path(tmp_path: Path) -> None:
    path = write_note(tmp_path, "note.md", "content")
    assert path == tmp_path / "note.md"


def test_write_note_creates_parent_directories(tmp_path: Path) -> None:
    path = write_note(tmp_path, "Specs/new/deep.md", "content")
    assert path.exists()
    assert (tmp_path / "Specs" / "new").is_dir()


def test_write_note_refuses_overwrite_without_force(tmp_path: Path) -> None:
    write_note(tmp_path, "note.md", "original")
    with pytest.raises(FileExistsError, match="already exists"):
        write_note(tmp_path, "note.md", "replacement")


def test_write_note_overwrites_with_force(tmp_path: Path) -> None:
    write_note(tmp_path, "note.md", "original")
    write_note(tmp_path, "note.md", "replacement", force=True)
    assert (tmp_path / "note.md").read_text(encoding="utf-8") == "replacement"


def test_write_note_raises_on_path_escape(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Path escape detected"):
        write_note(tmp_path, "../../etc/evil.md", "bad content")


def test_write_note_does_not_create_file_on_escape(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_note(tmp_path, "../../outside.md", "content")
    assert not (tmp_path.parent / "outside.md").exists()


def test_write_note_accepts_empty_content(tmp_path: Path) -> None:
    path = write_note(tmp_path, "empty.md", "")
    assert path.read_text(encoding="utf-8") == ""


def test_write_note_preserves_utf8_content(tmp_path: Path) -> None:
    content = "# Título\n\nContenido con ñ y émojis 🎉"
    path = write_note(tmp_path, "utf8.md", content)
    assert path.read_text(encoding="utf-8") == content


def test_write_then_read_round_trip_utf8(tmp_path: Path) -> None:
    content = "# Título\n\nContenido con ñ y émojis 🎉"
    write_note(tmp_path, "Specs/round_trip.md", content)
    assert read_note(tmp_path, "Specs/round_trip.md") == content


def test_write_note_d100_content_file_and_utf8_stdin(tmp_path: Path, monkeypatch):
    """D100: --content-file and binary UTF-8 stdin preserve Spanish accents on Windows."""
    import io
    from src import write_note as wn

    vault = tmp_path / "vault"
    vault.mkdir()
    src_file = tmp_path / "draft.md"
    text = "# Título con ñ, á, é, í, ó, ú y —\n"
    src_file.write_text(text, encoding="utf-8")

    wn.main(
        [
            "00_System/test_d100.md",
            "--content-file",
            str(src_file),
            "--vault",
            str(vault),
        ]
    )
    assert (vault / "00_System/test_d100.md").read_text(encoding="utf-8") == text

    # Binary UTF-8 stdin
    class FakeStdin:
        def __init__(self, data: bytes) -> None:
            self.buffer = io.BytesIO(data)

        def isatty(self) -> bool:
            return False

    monkeypatch.setattr(wn.sys, "stdin", FakeStdin(text.encode("utf-8")))
    wn.main(["00_System/test_d100_stdin.md", "--vault", str(vault)])
    assert (vault / "00_System/test_d100_stdin.md").read_text(encoding="utf-8") == text
