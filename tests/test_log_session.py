"""Tests for src/log_session.py"""

from __future__ import annotations

import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from src.log_session import DEFAULT_FOLDER, log_session, main, make_filename, slugify


class TestSlugify:
    def test_simple(self) -> None:
        assert slugify("Hello World") == "hello-world"

    def test_special_chars(self) -> None:
        assert slugify("API Test: Round #2") == "api-test-round-2"

    def test_strip_edge_hyphens(self) -> None:
        assert slugify("  --hello--  ") == "hello"

    def test_multiple_spaces(self) -> None:
        assert slugify("foo   bar") == "foo-bar"

    def test_already_slugged(self) -> None:
        assert slugify("my-session") == "my-session"


class TestMakeFilename:
    def test_format(self) -> None:
        d = datetime.date(2026, 5, 29)
        assert make_filename(d, "test-session") == "2026-05-29_test-session.md"

    def test_zero_padded_month(self) -> None:
        d = datetime.date(2026, 1, 3)
        assert make_filename(d, "foo") == "2026-01-03_foo.md"


class TestLogSession:
    def test_creates_file(self, tmp_path: Path) -> None:
        rel = log_session(
            tmp_path, "my-session", "# Hello", date=datetime.date(2026, 5, 29)
        )
        assert (tmp_path / rel).exists()

    def test_returns_relative_path(self, tmp_path: Path) -> None:
        rel = log_session(
            tmp_path, "my-session", "# Hello", date=datetime.date(2026, 5, 29)
        )
        assert rel == f"{DEFAULT_FOLDER}/2026-05-29_my-session.md"
        assert not Path(rel).is_absolute()

    def test_content_written_correctly(self, tmp_path: Path) -> None:
        content = "# Session\nSome notes here."
        rel = log_session(tmp_path, "notes", content, date=datetime.date(2026, 5, 29))
        assert (tmp_path / rel).read_text(encoding="utf-8") == content

    def test_utf8_content(self, tmp_path: Path) -> None:
        content = "# Sesión\nContenido con ñ y emojis 🎉"
        rel = log_session(
            tmp_path, "utf8-test", content, date=datetime.date(2026, 5, 29)
        )
        assert (tmp_path / rel).read_text(encoding="utf-8") == content

    def test_creates_parent_dirs(self, tmp_path: Path) -> None:
        rel = log_session(
            tmp_path, "deep", "content", folder="a/b/c", date=datetime.date(2026, 5, 29)
        )
        assert (tmp_path / rel).exists()

    def test_refuses_overwrite_without_force(self, tmp_path: Path) -> None:
        log_session(tmp_path, "s", "first", date=datetime.date(2026, 5, 29))
        with pytest.raises(FileExistsError):
            log_session(tmp_path, "s", "second", date=datetime.date(2026, 5, 29))

    def test_force_overwrites(self, tmp_path: Path) -> None:
        log_session(tmp_path, "s", "first", date=datetime.date(2026, 5, 29))
        rel = log_session(
            tmp_path, "s", "second", date=datetime.date(2026, 5, 29), force=True
        )
        assert (tmp_path / rel).read_text(encoding="utf-8") == "second"

    def test_path_escape_via_folder(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="escape"):
            log_session(
                tmp_path,
                "test",
                "content",
                folder="../../../etc",
                date=datetime.date(2026, 5, 29),
            )

    def test_uses_today_by_default(self, tmp_path: Path) -> None:
        today = datetime.date.today()
        rel = log_session(tmp_path, "today-test", "content")
        assert today.isoformat() in rel

    def test_custom_folder(self, tmp_path: Path) -> None:
        rel = log_session(
            tmp_path,
            "s",
            "content",
            folder="Custom_Folder",
            date=datetime.date(2026, 5, 29),
        )
        assert rel.startswith("Custom_Folder/")

    def test_default_folder_is_20_checkpoints(self, tmp_path: Path) -> None:
        assert DEFAULT_FOLDER == "20_Checkpoints"
        rel = log_session(tmp_path, "s", "content", date=datetime.date(2026, 5, 29))
        assert rel.startswith("20_Checkpoints/")

    def test_empty_slug_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            log_session(tmp_path, "", "content", date=datetime.date(2026, 5, 29))

    def test_whitespace_slug_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            log_session(tmp_path, "   ", "content", date=datetime.date(2026, 5, 29))


class TestMain:
    def test_writes_note(self, tmp_path: Path) -> None:
        main(
            [
                "my-slug",
                "--content",
                "# Test",
                "--vault",
                str(tmp_path),
                "--date",
                "2026-05-29",
            ]
        )
        expected = tmp_path / DEFAULT_FOLDER / "2026-05-29_my-slug.md"
        assert expected.exists()
        assert expected.read_text(encoding="utf-8") == "# Test"

    def test_prints_relative_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        main(
            [
                "my-slug",
                "--content",
                "x",
                "--vault",
                str(tmp_path),
                "--date",
                "2026-05-29",
            ]
        )
        out = capsys.readouterr().out
        assert f"{DEFAULT_FOLDER}/2026-05-29_my-slug.md" in out

    def test_refuses_overwrite_exits_1(self, tmp_path: Path) -> None:
        main(
            [
                "s",
                "--content",
                "first",
                "--vault",
                str(tmp_path),
                "--date",
                "2026-05-29",
            ]
        )
        with pytest.raises(SystemExit) as exc_info:
            main(
                [
                    "s",
                    "--content",
                    "second",
                    "--vault",
                    str(tmp_path),
                    "--date",
                    "2026-05-29",
                ]
            )
        assert exc_info.value.code == 1

    def test_force_flag_overwrites(self, tmp_path: Path) -> None:
        main(
            [
                "s",
                "--content",
                "first",
                "--vault",
                str(tmp_path),
                "--date",
                "2026-05-29",
            ]
        )
        main(
            [
                "s",
                "--content",
                "second",
                "--vault",
                str(tmp_path),
                "--date",
                "2026-05-29",
                "--force",
            ]
        )
        note = tmp_path / DEFAULT_FOLDER / "2026-05-29_s.md"
        assert note.read_text(encoding="utf-8") == "second"

    def test_no_content_tty_exits_1(self, tmp_path: Path) -> None:
        with patch("sys.stdin") as mock_stdin:
            mock_stdin.isatty.return_value = True
            with pytest.raises(SystemExit) as exc_info:
                main(["s", "--vault", str(tmp_path)])
            assert exc_info.value.code == 1
