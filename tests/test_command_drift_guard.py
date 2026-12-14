"""Tests for src/command_drift_guard.py (tmp_path only; never the real repo)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src.command_drift_guard import (
    ABSENT,
    EMPTY_OUTPUT,
    IMPORT_FAILED,
    IMPORT_ONLY,
    OK,
    SYNTAX_MISMATCH,
    extract_invocations,
    scan_docs,
    verify_command,
)


def _write_module(root: Path, module: str, source: str) -> None:
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "__init__.py").touch()
    (root / "src" / f"{module}.py").write_text(source, encoding="utf-8")


def _argparse_main(flag: str = "--vault", positional: str | None = None) -> str:
    positionals = f'parser.add_argument("{positional}")' if positional else ""
    return f"""
from __future__ import annotations
import argparse

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    {positionals}
    parser.add_argument("{flag}", action="store_true")
    return parser

def main(argv=None) -> int:
    _build_parser().parse_args(argv)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
"""


def test_extract_invocations_captures_module_and_flags() -> None:
    text = """
    Run it as `python3 -m src.vault_search --vault /x --tag foo query`
    and also `python3 -m src.vault_links --vault /y`.
    """
    invocations = extract_invocations(text)
    assert ("vault_search", ("--tag", "--vault")) in invocations
    assert ("vault_links", ("--vault",)) in invocations


def test_extract_invocations_dedupes_flags() -> None:
    text = """
    `python3 -m src.telemetry --event-type a --path /x`
    and again `python3 -m src.telemetry --event-type b`
    """
    invocations = extract_invocations(text)
    assert ("telemetry", ("--event-type", "--path")) in invocations


def test_verify_command_absent(tmp_path: Path) -> None:
    check = verify_command(
        "missing_mod", ("--x",), src_dir=tmp_path / "src", python=sys.executable
    )
    assert check.status == ABSENT
    assert check.module == "missing_mod"


def test_verify_command_import_only(tmp_path: Path) -> None:
    _write_module(tmp_path, "library_mod", '"""No entry point."""\nVALUE = 1\n')
    check = verify_command(
        "library_mod", ("--x",), src_dir=tmp_path / "src", python=sys.executable
    )
    assert check.status == IMPORT_ONLY


def test_verify_command_ok(tmp_path: Path) -> None:
    _write_module(tmp_path, "ok_mod", _argparse_main("--vault"))
    check = verify_command(
        "ok_mod", ("--vault",), src_dir=tmp_path / "src", python=sys.executable
    )
    assert check.status == OK


def test_verify_command_ok_when_flag_on_wrapped_usage_line(tmp_path: Path) -> None:
    _write_module(tmp_path, "wrap_mod", _argparse_main("--very-long-flag"))
    check = verify_command(
        "wrap_mod",
        ("--very-long-flag",),
        src_dir=tmp_path / "src",
        python=sys.executable,
    )
    assert check.status == OK


def test_verify_command_syntax_mismatch(tmp_path: Path) -> None:
    _write_module(tmp_path, "strict_mod", _argparse_main("--tag"))
    check = verify_command(
        "strict_mod", ("--vault",), src_dir=tmp_path / "src", python=sys.executable
    )
    assert check.status == SYNTAX_MISMATCH
    assert "--vault" in check.evidence


def test_verify_command_import_failed(tmp_path: Path) -> None:
    _write_module(
        tmp_path,
        "broken_mod",
        'from __future__ import annotations\nraise RuntimeError("boom")\n',
    )
    check = verify_command(
        "broken_mod", (), src_dir=tmp_path / "src", python=sys.executable
    )
    assert check.status == IMPORT_FAILED


def test_scan_docs_aggregates_flags_and_reports_drift(tmp_path: Path) -> None:
    _write_module(tmp_path, "good_mod", _argparse_main("--vault"))
    _write_module(tmp_path, "bad_mod", _argparse_main("--tag"))

    docs = [
        "python3 -m src.good_mod --vault /a",
        "python3 -m src.bad_mod --vault /a\npython3 -m src.good_mod --help",
        "python3 -m src.missing_here --any",
    ]
    report = scan_docs(docs, src_dir=tmp_path / "src", python=sys.executable)

    by_module = {check.module: check for check in report.checks}
    assert by_module["good_mod"].status == OK
    assert by_module["bad_mod"].status == SYNTAX_MISMATCH
    assert by_module["missing_here"].status == ABSENT
    assert len(report.drift) == 2
    assert not report.clean


def test_scan_docs_clean_when_all_match(tmp_path: Path) -> None:
    _write_module(tmp_path, "only_mod", _argparse_main("--vault"))
    report = scan_docs(
        ["python3 -m src.only_mod --vault /x"],
        src_dir=tmp_path / "src",
        python=sys.executable,
    )
    assert report.clean
    assert len(report.checks) == 1


def test_cli_reports_absent_to_stderr(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "CHEATSHEET_COMMANDS.md").write_text(
        "python3 -m src.ghost_mod --x\n", encoding="utf-8"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.command_drift_guard",
            "--docs",
            str(tmp_path / "docs" / "CHEATSHEET_COMMANDS.md"),
            "--src",
            str(tmp_path / "src"),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert "ghost_mod: absent" in result.stdout
