"""Tests for src/frontmatter_schema.py (T15: schemas per document type).

The module is read-only: it parses frontmatter, validates it against the
per-type schema, and reports derived counters. It never writes or rewrites
notes. Checkpoints with unparseable frontmatter are catalogued as immutable,
not reported as new failures.
"""

from __future__ import annotations

import pytest

from src.frontmatter_schema import (
    CATALOGUED_PARSE_FAILURES,
    classify,
    main,
    parse_frontmatter,
    required_keys,
    scan_vault,
    validate_note,
)


def _write(root, relative: str, content: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# --- parse_frontmatter -----------------------------------------------------


def test_parse_frontmatter_valid():
    text = "---\ntitle: Foo\ntype: spec\ntags: [spec]\n---\n# Foo\n"
    data, error = parse_frontmatter(text)
    assert error is None
    assert data["title"] == "Foo"
    assert data["type"] == "spec"


def test_parse_frontmatter_no_frontmatter():
    data, error = parse_frontmatter("# Foo\n")
    assert data is None
    assert error is None


def test_parse_frontmatter_colon_in_title():
    data, error = parse_frontmatter("---\ntitle: Foo: Bar\ntype: spec\n---\n")
    assert data is None
    assert error is not None


def test_parse_frontmatter_hash_in_tags():
    data, error = parse_frontmatter("---\ntags: [#spec, python]\n---\n")
    assert data is None
    assert error is not None


# --- required_keys ---------------------------------------------------------


def test_required_keys_spec():
    assert required_keys("spec") == ("title", "type", "tags")


def test_required_keys_checkpoint():
    assert required_keys("checkpoint") == ("title", "type", "tags")


def test_required_keys_native():
    assert required_keys("native") == ("name", "description", "tags")


def test_required_keys_unknown_raises():
    with pytest.raises(KeyError):
        required_keys("bogus")


# --- classify --------------------------------------------------------------


def test_classify_by_type():
    assert classify({"type": "checkpoint", "title": "x"}) == "checkpoint"


def test_classify_native_by_name():
    assert classify({"name": "coder", "description": "d"}) == "native"


def test_classify_no_type_no_name():
    assert classify({"id": "x"}) == "unknown"


# --- validate_note ---------------------------------------------------------


def test_validate_note_valid_spec():
    text = "---\ntitle: Foo\ntype: spec\ntags: [spec]\n---\n"
    issue, doc_type = validate_note("10_Specs/foo.md", text)
    assert issue is None
    assert doc_type == "spec"


def test_validate_note_missing_title():
    text = "---\ntype: spec\ntags: [spec]\n---\n"
    issue, doc_type = validate_note("10_Specs/foo.md", text)
    assert issue is not None
    assert issue.kind == "missing_key"
    assert "title" in issue.detail


def test_validate_note_unknown_type():
    text = "---\ntitle: Foo\ntype: bogus\ntags: [x]\n---\n"
    issue, doc_type = validate_note("10_Specs/foo.md", text)
    assert issue is not None
    assert issue.kind == "unknown_type"


def test_validate_note_parse_error():
    text = "---\ntitle: Foo: Bar\n---\n"
    issue, doc_type = validate_note("10_Specs/foo.md", text)
    assert issue is not None
    assert issue.kind == "parse_error"


def test_validate_note_native_skill():
    text = "---\nname: foo\ndescription: d\ntags: [skill]\n---\n"
    issue, doc_type = validate_note("30_Skills/skills/foo/SKILL.md", text)
    assert issue is None
    assert doc_type == "native"


def test_validate_note_no_frontmatter():
    issue, doc_type = validate_note("10_Specs/foo.md", "# Foo\n")
    assert issue is None
    assert doc_type is None


# --- scan_vault ------------------------------------------------------------


def test_scan_vault_clean(tmp_path):
    _write(
        tmp_path, "10_Specs/foo.md", "---\ntitle: Foo\ntype: spec\ntags: [spec]\n---\n"
    )
    report = scan_vault(tmp_path)
    assert report.notes == 1
    assert report.blocking is False


def test_scan_vault_catalogued_parse_failure_not_blocking(tmp_path):
    _write(
        tmp_path,
        "20_Checkpoints/2026-08-13_agent-usage-evidence.md",
        "---\ntitle: Agent usage evidence: two real tasks\ntype: checkpoint\n---\n",
    )
    report = scan_vault(tmp_path)
    assert report.blocking is False
    assert any(i.catalogued for i in report.parse_failures)


def test_scan_vault_new_parse_failure_blocking(tmp_path):
    _write(tmp_path, "10_Specs/foo.md", "---\ntitle: Foo: Bar\n---\n")
    report = scan_vault(tmp_path)
    assert report.blocking is True


def test_scan_vault_schema_violation_canonical_blocking(tmp_path):
    _write(tmp_path, "10_Specs/foo.md", "---\ntype: spec\ntags: [spec]\n---\n")
    report = scan_vault(tmp_path)
    assert report.blocking is True


def test_scan_vault_legacy_violation_not_blocking(tmp_path):
    _write(
        tmp_path,
        "copilot/x.md",
        "---\ncopilot-command-slash-enabled: true\n---\n",
    )
    report = scan_vault(tmp_path)
    assert report.blocking is False


def test_scan_vault_type_counts(tmp_path):
    _write(tmp_path, "10_Specs/a.md", "---\ntitle: A\ntype: spec\ntags: [spec]\n---\n")
    _write(tmp_path, "10_Specs/b.md", "---\ntitle: B\ntype: spec\ntags: [spec]\n---\n")
    _write(
        tmp_path,
        "20_Checkpoints/c.md",
        "---\ntitle: C\ntype: checkpoint\ntags: [checkpoint]\n---\n",
    )
    report = scan_vault(tmp_path)
    assert report.type_counts["spec"] == 2
    assert report.type_counts["checkpoint"] == 1


def test_scan_vault_no_frontmatter_counted(tmp_path):
    _write(tmp_path, "00_System/decision-log.md", "# Decision log\n")
    _write(
        tmp_path, "10_Specs/foo.md", "---\ntitle: Foo\ntype: spec\ntags: [spec]\n---\n"
    )
    report = scan_vault(tmp_path)
    assert report.no_frontmatter == 1
    assert report.blocking is False


def test_scan_vault_skips_frankenbrain_derived_artifacts(tmp_path):
    _write(
        tmp_path,
        ".frankenbrain/GRAPH_REPORT.md",
        "---\ngenerated_by: navi\nregenerable: true\n---\n",
    )
    _write(
        tmp_path, "10_Specs/foo.md", "---\ntitle: Foo\ntype: spec\ntags: [spec]\n---\n"
    )
    report = scan_vault(tmp_path)
    assert report.notes == 1
    assert report.blocking is False


def test_catalogued_paths_are_checkpoints():
    for path in CATALOGUED_PARSE_FAILURES:
        assert path.startswith("20_Checkpoints/")


# --- CLI -------------------------------------------------------------------


def test_main_clean(tmp_path, capsys):
    _write(
        tmp_path, "10_Specs/foo.md", "---\ntitle: Foo\ntype: spec\ntags: [spec]\n---\n"
    )
    assert main(["--vault", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "scanned" in out


def test_main_blocking(tmp_path):
    _write(tmp_path, "10_Specs/foo.md", "---\ntitle: Foo: Bar\n---\n")
    assert main(["--vault", str(tmp_path)]) == 1


# --- verifiedAt freshness window (harvest IP-6) -----------------------------


def _catalog(verified: str) -> str:
    return (
        f"---\ntitle: Cat\ntype: spec\ntags: [spec]\nverifiedAt: {verified}\n---\n# C\n"
    )


def test_stale_verified_flags_expired_and_keeps_fresh(tmp_path):
    from datetime import date

    from src.frontmatter_schema import stale_verified

    _write(tmp_path, "10_Specs/old.md", _catalog("2026-08-01"))
    _write(tmp_path, "10_Specs/fresh.md", _catalog("2026-11-20"))
    _write(tmp_path, "10_Specs/none.md", "---\ntitle: N\ntype: spec\ntags: [s]\n---\n")
    _write(tmp_path, "10_Specs/bad.md", _catalog("not-a-date"))
    stale = stale_verified(tmp_path, date(2026, 12, 4))
    assert stale == [("10_Specs/old.md", 125)]


def test_stale_verified_boundary_is_inclusive_of_90_days(tmp_path):
    from datetime import date

    from src.frontmatter_schema import stale_verified

    _write(tmp_path, "10_Specs/edge.md", _catalog("2026-09-05"))
    assert stale_verified(tmp_path, date(2026, 12, 4)) == []


def test_main_warns_on_stale_verified_without_failing(tmp_path, capsys):
    _write(tmp_path, "10_Specs/old.md", _catalog("2020-01-01"))
    assert main(["--vault", str(tmp_path)]) == 0
    assert "warning: 10_Specs/old.md: verifiedAt" in capsys.readouterr().out
