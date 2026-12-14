"""U-WRITE-01: the vault has exactly one note-writing implementation.

Before this unit, `write_note.write_note` and `log_session.log_session` each
carried their own copy of the same six lines: resolve the path, refuse to
clobber, mkdir the parent, write the text. Two copies of a rule is two places
to harden it, and U-WRITE-02 has to add `expect_head` and atomic writes to
*the* writer -- singular. So the duplication is removed first, on its own,
with no behaviour change.

These tests pin the equivalence rather than the implementation: whatever
`write_note_file` ends up doing, both public entry points must do the same
thing, and must keep doing exactly what they did before.
"""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from src._vault import write_note_file
from src.log_session import log_session
from src.write_note import write_note

CONTENT = "# Title\n\nbody with unicode: ñ á 日本語\n"
DATE = datetime.date(2026, 8, 10)


class TestSingleWriterExists:
    """The shared helper is a real, importable symbol in the shared module."""

    def test_write_note_file_writes_and_returns_resolved_path(
        self, tmp_path: Path
    ) -> None:
        written = write_note_file(tmp_path, "10_Specs/note.md", CONTENT)

        assert written == (tmp_path / "10_Specs" / "note.md").resolve()
        assert written.read_text(encoding="utf-8") == CONTENT

    def test_creates_missing_parent_directories(self, tmp_path: Path) -> None:
        written = write_note_file(tmp_path, "a/b/c/deep.md", CONTENT)

        assert written.is_file()
        assert written.parent.is_dir()


class TestBothEntryPointsAgree:
    """The two public writers must produce byte-identical results."""

    def test_same_input_yields_identical_bytes(self, tmp_path: Path) -> None:
        via_write_note = tmp_path / "via_write_note"
        via_log_session = tmp_path / "via_log_session"
        via_write_note.mkdir()
        via_log_session.mkdir()

        write_note(via_write_note, "20_Checkpoints/2026-08-10_x.md", CONTENT)
        log_session(via_log_session, "x", CONTENT, date=DATE)

        a = (via_write_note / "20_Checkpoints" / "2026-08-10_x.md").read_bytes()
        b = (via_log_session / "20_Checkpoints" / "2026-08-10_x.md").read_bytes()
        assert a == b


class TestPathEscapeRejectedEverywhere:
    """Path safety is not something either caller may opt out of."""

    def test_write_note_file_rejects_escape(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Path escape"):
            write_note_file(tmp_path, "../outside.md", CONTENT)

    def test_write_note_rejects_escape(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Path escape"):
            write_note(tmp_path, "../outside.md", CONTENT)

    def test_log_session_rejects_escape(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="Path escape"):
            log_session(tmp_path, "x", CONTENT, folder="..", date=DATE)


class TestNoClobberEverywhere:
    """Refusing to overwrite, and the --force escape hatch, behave the same."""

    def test_write_note_file_refuses_existing(self, tmp_path: Path) -> None:
        write_note_file(tmp_path, "n.md", "first")

        with pytest.raises(FileExistsError, match="Note already exists"):
            write_note_file(tmp_path, "n.md", "second")

        assert (tmp_path / "n.md").read_text(encoding="utf-8") == "first"

    def test_write_note_file_force_overwrites(self, tmp_path: Path) -> None:
        write_note_file(tmp_path, "n.md", "first")
        write_note_file(tmp_path, "n.md", "second", force=True)

        assert (tmp_path / "n.md").read_text(encoding="utf-8") == "second"

    def test_both_entry_points_refuse_existing(self, tmp_path: Path) -> None:
        a = tmp_path / "a"
        b = tmp_path / "b"
        a.mkdir()
        b.mkdir()
        write_note(a, "20_Checkpoints/2026-08-10_x.md", "first")
        log_session(b, "x", "first", date=DATE)

        with pytest.raises(FileExistsError):
            write_note(a, "20_Checkpoints/2026-08-10_x.md", "second")
        with pytest.raises(FileExistsError):
            log_session(b, "x", "second", date=DATE)
