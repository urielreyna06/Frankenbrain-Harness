"""Tests for src/delegate_validate.py: delegated output gate."""

from __future__ import annotations

from src.delegate_validate import persist_if_valid, validate_output

GOOD = "---\ntitle: T\ntype: spec\ntags: [a]\n---\nSee src/x.py:12 for details.\n"
KIND = "---\ntitle: T\nkind: spec\ntags: [a]\n---\nSee src/x.py:12\n"
NO_CITE = "---\ntitle: T\ntype: spec\ntags: [a]\n---\nNo refs here.\n"


def test_kind_instead_of_type_is_no_go():
    verdict = validate_output(KIND, "spec", require_citations=False)

    assert not verdict.ok
    assert "kind_instead_of_type" in verdict.errors


def test_missing_citations_is_no_go():
    verdict = validate_output(NO_CITE, "spec", require_citations=True)

    assert not verdict.ok
    assert "missing_citations" in verdict.errors


def test_corrected_output_persists_and_result_recorded(tmp_path):
    dest = tmp_path / "out.md"

    first = persist_if_valid(KIND, dest, "spec", True, attempt=1)
    assert not first.ok and not dest.exists()

    second = persist_if_valid(GOOD, dest, "spec", True, attempt=2)
    assert second.ok and second.attempt == 2
    assert dest.read_text(encoding="utf-8") == GOOD


def test_valid_without_citation_requirement_ok():
    assert validate_output(NO_CITE, "spec", require_citations=False).ok


def test_wikilink_counts_as_citation():
    text = NO_CITE.replace("No refs here.", "See [[note]]")
    assert validate_output(text, "spec", require_citations=True).ok


def test_type_mismatch_is_no_go():
    verdict = validate_output(GOOD, "checkpoint", require_citations=False)

    assert "type_mismatch" in verdict.errors


def test_no_go_does_not_overwrite_existing_dest(tmp_path):
    dest = tmp_path / "out.md"
    dest.write_text("original", encoding="utf-8")

    verdict = persist_if_valid(KIND, dest, "spec", True)

    assert not verdict.ok
    assert dest.read_text(encoding="utf-8") == "original"
