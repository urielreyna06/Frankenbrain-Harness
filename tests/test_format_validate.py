"""Tests for src/format_validate.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from src import format_validate
from src.format_validate import (
    MissingDependency,
    Problem,
    main,
    validate_ini,
    validate_json,
    validate_paths,
    validate_yaml,
)

# --- per-format parsing ---------------------------------------------------


def test_accepts_valid_json():
    assert validate_json('{"a": 1}') is None


def test_rejects_invalid_json():
    with pytest.raises(ValueError):
        validate_json('{"a": 1,}')


def test_accepts_valid_ini():
    assert validate_ini("[pytest]\nx = 1\n") is None


def test_rejects_invalid_ini():
    with pytest.raises(ValueError):
        validate_ini("no section header\n")


def test_accepts_valid_yaml_when_the_parser_is_available():
    pytest.importorskip("yaml")

    assert validate_yaml("a: 1\n") is None


def test_rejects_invalid_yaml_when_the_parser_is_available():
    pytest.importorskip("yaml")

    with pytest.raises(ValueError):
        validate_yaml("a: [1, 2\n")


# --- a missing dependency must fail loudly, never be skipped --------------


def test_yaml_validation_raises_when_the_parser_is_missing(monkeypatch):
    # Arrange -- simulate PyYAML not being installed.
    def _no_yaml():
        raise ImportError("No module named 'yaml'")

    monkeypatch.setattr(format_validate, "_import_yaml", _no_yaml)

    # Act / Assert
    with pytest.raises(MissingDependency) as excinfo:
        validate_yaml("a: 1\n")

    assert "PyYAML" in str(excinfo.value)


def test_missing_parser_is_reported_as_a_problem_not_a_silent_pass(
    tmp_path: Path, monkeypatch
):
    """A format we cannot check must fail the run, not quietly succeed."""

    # Arrange
    def _no_yaml():
        raise ImportError("No module named 'yaml'")

    monkeypatch.setattr(format_validate, "_import_yaml", _no_yaml)
    (tmp_path / "conf.yaml").write_text("a: 1\n", encoding="utf-8")

    # Act
    problems = validate_paths([Path("conf.yaml")], root=tmp_path)

    # Assert
    assert len(problems) == 1
    assert "PyYAML" in problems[0].message


# --- traversal ------------------------------------------------------------


def test_reports_the_offending_path(tmp_path: Path):
    (tmp_path / "bad.json").write_text("{oops}", encoding="utf-8")

    problems = validate_paths([Path("bad.json")], root=tmp_path)

    assert [p.path for p in problems] == ["bad.json"]


def test_ignores_formats_without_a_validator(tmp_path: Path):
    (tmp_path / "notes.md").write_text("# not parsed\n", encoding="utf-8")

    assert validate_paths([Path("notes.md")], root=tmp_path) == []


def test_returns_empty_when_every_file_is_valid(tmp_path: Path):
    (tmp_path / "ok.json").write_text('{"a": 1}', encoding="utf-8")
    (tmp_path / "ok.ini").write_text("[s]\nk = v\n", encoding="utf-8")

    assert validate_paths([Path("ok.json"), Path("ok.ini")], root=tmp_path) == []


def test_missing_file_is_reported_rather_than_ignored(tmp_path: Path):
    problems = validate_paths([Path("gone.json")], root=tmp_path)

    assert len(problems) == 1


# --- CLI ------------------------------------------------------------------


def test_main_exits_nonzero_on_an_invalid_file(tmp_path: Path, capsys):
    (tmp_path / "bad.json").write_text("{oops}", encoding="utf-8")

    code = main(["--root", str(tmp_path), "--paths", "bad.json"])

    assert code != 0
    assert "bad.json" in capsys.readouterr().out


def test_main_exits_zero_when_all_files_parse(tmp_path: Path):
    (tmp_path / "ok.json").write_text('{"a": 1}', encoding="utf-8")

    assert main(["--root", str(tmp_path), "--paths", "ok.json"]) == 0


def test_problem_renders_path_and_message():
    assert "x.json" in str(Problem(path="x.json", message="broken"))
