"""U-KSP-01: Kaizen Task Spec Generator tests.

Covers src/kaizen_task_spec_generator.py. Uses tmp_path so the real
docs/units/ directory is never touched.
"""

from datetime import datetime
from pathlib import Path

import pytest

from src.kaizen_task_spec_generator import generate_spec

FIXED_NOW = datetime(2026, 8, 7)


def test_generates_spec_file_with_expected_name_and_sections(tmp_path):
    result = generate_spec(
        "U-KSP-01",
        "Kaizen Task Spec Generator",
        "docs",
        tmp_path,
        now=FIXED_NOW,
    )

    expected = tmp_path / "U-KSP-01_kaizen-task-spec-generator.md"
    assert result == expected
    assert expected.exists()

    content = expected.read_text(encoding="utf-8")
    for section in [
        "## 1. Boundary",
        "## 2. Contract",
        "## 3. Decision log",
        "## 4. Failure modes",
        "## 5. Test strategy",
        "## 6. Resource budget",
        "## 7. Links",
    ]:
        assert section in content
    assert "U-KSP-01" in content
    assert "2026-08-07" in content


def test_dry_run_does_not_create_file(tmp_path):
    result = generate_spec(
        "U-KSP-01",
        "Kaizen Task Spec Generator",
        None,
        tmp_path,
        dry_run=True,
        now=FIXED_NOW,
    )

    assert result == tmp_path / "U-KSP-01_kaizen-task-spec-generator.md"
    assert not result.exists()


def test_refuses_to_overwrite_existing_file(tmp_path):
    target = tmp_path / "U-KSP-01_kaizen-task-spec-generator.md"
    target.write_text("original content", encoding="utf-8")

    with pytest.raises(FileExistsError):
        generate_spec(
            "U-KSP-01",
            "Kaizen Task Spec Generator",
            None,
            tmp_path,
            now=FIXED_NOW,
        )

    assert target.read_text(encoding="utf-8") == "original content"


def test_slug_normalizes_weird_title(tmp_path):
    result = generate_spec(
        "FB-X",
        "  Mi Spec! @#$ con / Símbolos  ",
        None,
        tmp_path,
        now=FIXED_NOW,
    )

    assert result.name == "FB-X_mi-spec-con-simbolos.md"
    assert result.exists()


def test_output_dir_is_created_when_missing(tmp_path):
    nested = tmp_path / "a" / "b" / "c"
    assert not nested.exists()

    result = generate_spec("FB-Y", "Deep Nesting", None, nested, now=FIXED_NOW)

    assert nested.is_dir()
    assert result.exists()
