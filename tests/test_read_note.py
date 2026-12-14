"""Tests for src/read_note.py — all use tmp_path, no vault dependency."""

from __future__ import annotations

import pytest
from pathlib import Path

from src.read_note import _resolve_note, _summarise, read_note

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
# _summarise
# ---------------------------------------------------------------------------


def test_summarise_returns_heading_and_first_paragraph() -> None:
    content = "# My Note\n\nFirst paragraph line one.\nFirst paragraph line two.\n\nSecond paragraph."
    result = _summarise(content)
    assert result.startswith("# My Note")
    assert "First paragraph line one." in result
    assert "Second paragraph." not in result


def test_summarise_falls_back_to_first_lines_when_no_heading() -> None:
    content = "\n".join(["line 1", "line 2", "line 3", "line 4", "line 5", "line 6"])
    result = _summarise(content)
    assert "line 5" in result
    assert "line 6" not in result


def test_summarise_skips_blank_lines_before_heading() -> None:
    content = "\n\n# Title\n\nBody text."
    result = _summarise(content)
    assert "# Title" in result
    assert "Body text." in result


# ---------------------------------------------------------------------------
# read_note
# ---------------------------------------------------------------------------


def test_read_note_returns_full_content(tmp_path: Path) -> None:
    note = tmp_path / "note.md"
    note.write_text("# Hello\n\nFull content here.", encoding="utf-8")
    result = read_note(tmp_path, "note.md", summary=False)
    assert result == "# Hello\n\nFull content here."


def test_read_note_returns_summary(tmp_path: Path) -> None:
    note = tmp_path / "note.md"
    note.write_text("# Hello\n\nSummary line.\n\nExtra content.", encoding="utf-8")
    result = read_note(tmp_path, "note.md", summary=True)
    assert "# Hello" in result
    assert "Summary line." in result
    assert "Extra content." not in result


def test_read_note_raises_on_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Note not found"):
        read_note(tmp_path, "does_not_exist.md")


def test_read_note_raises_on_path_escape(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Path escape detected"):
        read_note(tmp_path, "../../etc/passwd")


def test_read_note_reads_nested_path(tmp_path: Path) -> None:
    subdir = tmp_path / "Specs"
    subdir.mkdir()
    note = subdir / "my_spec.md"
    note.write_text("# Spec\n\nContent.", encoding="utf-8")
    result = read_note(tmp_path, "Specs/my_spec.md")
    assert "# Spec" in result


# ---------------------------------------------------------------------------
# CLI exit codes (contract: 0 on success, 1 on any error, no silent success)
# ---------------------------------------------------------------------------


def _run_cli(
    tmp_path: Path, note_path: str, extra_args: list[str] | None = None
) -> int:
    from src.read_note import main

    argv = [note_path, "--vault", str(tmp_path)] + (extra_args or [])
    try:
        main(argv)
        return 0
    except SystemExit as exc:
        return exc.code if exc.code is not None else 0


def test_cli_exits_zero_on_success(tmp_path: Path, capsys) -> None:
    note = tmp_path / "note.md"
    note.write_text("# Hello", encoding="utf-8")
    assert _run_cli(tmp_path, "note.md") == 0
    captured = capsys.readouterr()
    assert "# Hello" in captured.out


def test_cli_full_output_is_byte_exact(tmp_path: Path, capsys) -> None:
    # D039: print() appended one "\n", so bridge exports were not byte-faithful.
    for name, content in [("nl.md", "# A\n\nbody\n"), ("no-nl.md", "# B\nbody")]:
        (tmp_path / name).write_text(content, encoding="utf-8")
        assert _run_cli(tmp_path, name) == 0
        assert capsys.readouterr().out == content


def test_cli_summary_output_still_ends_with_newline(tmp_path: Path, capsys) -> None:
    (tmp_path / "note.md").write_text("# Title\n\nFirst paragraph.\n", encoding="utf-8")
    assert _run_cli(tmp_path, "note.md", ["--summary"]) == 0
    assert capsys.readouterr().out.endswith("\n")


def test_cli_exits_nonzero_on_missing_note(tmp_path: Path) -> None:
    assert _run_cli(tmp_path, "does_not_exist.md") == 1


def test_cli_exits_nonzero_on_path_escape(tmp_path: Path) -> None:
    assert _run_cli(tmp_path, "../../etc/passwd") == 1


def test_cli_exits_nonzero_when_vault_missing(tmp_path: Path) -> None:
    assert _run_cli(tmp_path / "no_such_vault", "note.md") == 1


def test_cli_prints_error_to_stderr_not_stdout(tmp_path: Path, capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        from src.read_note import main

        main(["does_not_exist.md", "--vault", str(tmp_path)])
    assert excinfo.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Note not found" in captured.err


def test_cli_exits_nonzero_on_missing_relative_dir(tmp_path: Path) -> None:
    assert _run_cli(tmp_path, "Nested/note.md") == 1


def test_cli_resolves_va_root_when_no_vault_flag(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """T03: a reader must resolve the same vault as status does under
    VAULT_ROOT. Without the fix, read_note reads DEFAULT_VAULT and ignores
    the environment, so the preflight and the operation disagree."""
    vault = tmp_path / "vault"
    (vault / "00_System").mkdir(parents=True)
    note = vault / "t03-red-va-root-note.md"
    note.write_text("# Hello from VAULT_ROOT", encoding="utf-8")
    monkeypatch.setenv("VAULT_ROOT", str(vault))
    monkeypatch.delenv("FRANKENBRAIN_VAULT", raising=False)

    from src.read_note import main

    try:
        main(["t03-red-va-root-note.md"])
        code = 0
    except SystemExit as exc:
        code = exc.code if exc.code is not None else 0
    assert code == 0
    assert "# Hello from VAULT_ROOT" in capsys.readouterr().out
