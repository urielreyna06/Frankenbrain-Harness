"""Tests for src/vault_search.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.vault_search import (
    SearchHit,
    main,
    parse_tags,
    rank_notes,
    search_notes,
    search_vault,
)

_INLINE = "---\ntitle: A\ntype: spec\ntags: [spec, vault]\n---\nbody alpha\n"
_BLOCK = "---\ntitle: B\ntags:\n  - one\n  - two\n---\nbody beta\n"


def test_parse_tags_inline():
    assert parse_tags(_INLINE) == ["spec", "vault"]


def test_parse_tags_block():
    assert parse_tags(_BLOCK) == ["one", "two"]


def test_parse_tags_none_when_no_frontmatter():
    assert parse_tags("no frontmatter here") == []


def test_search_substring_case_insensitive_by_default():
    hits = search_notes({"a.md": "Hello World"}, "world")
    assert hits == [SearchHit("a.md", 1, "Hello World")]


def test_search_case_sensitive_excludes_wrong_case():
    assert search_notes({"a.md": "Hello World"}, "world", case_sensitive=True) == []


def test_search_results_sorted_by_path_then_line():
    notes = {"b.md": "x\nfoo", "a.md": "foo"}
    hits = search_notes(notes, "foo")
    assert [(h.path, h.line_number) for h in hits] == [("a.md", 1), ("b.md", 2)]


def test_search_tag_filter_includes_only_tagged_notes():
    notes = {"tagged.md": _INLINE, "plain.md": "body alpha"}
    hits = search_notes(notes, "alpha", tag="vault")
    assert [h.path for h in hits] == ["tagged.md"]


def test_search_empty_query_raises():
    with pytest.raises(ValueError):
        search_notes({"a.md": "x"}, "   ")


def test_search_vault_finds_across_files(tmp_path: Path):
    (tmp_path / "10_Specs").mkdir()
    (tmp_path / "10_Specs" / "s.md").write_text("needle here", encoding="utf-8")
    (tmp_path / "note.md").write_text("nothing", encoding="utf-8")
    hits = search_vault(tmp_path, "needle")
    assert [h.path for h in hits] == ["10_Specs/s.md"]


def test_search_vault_folder_scope(tmp_path: Path):
    (tmp_path / "10_Specs").mkdir()
    (tmp_path / "10_Specs" / "s.md").write_text("needle", encoding="utf-8")
    (tmp_path / "other.md").write_text("needle", encoding="utf-8")
    hits = search_vault(tmp_path, "needle", folder="10_Specs")
    assert [h.path for h in hits] == ["10_Specs/s.md"]


def test_search_vault_missing_folder_is_empty(tmp_path: Path):
    assert search_vault(tmp_path, "x", folder="nope") == []


def test_cli_json_zero_hits_warns_against_inventing_vault_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    main(["absent", "--vault", str(tmp_path), "--json"])

    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "no_matches"
    assert output["hits"] == []
    assert (
        output["hint"]
        == "No matching notes found; do not infer or fabricate vault content."
    )


def test_cli_json_matches_have_ok_status(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    (tmp_path / "note.md").write_text("needle", encoding="utf-8")
    main(["needle", "--vault", str(tmp_path), "--json"])

    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "ok"
    assert output["hits"] == [{"path": "note.md", "line_number": 1, "line": "needle"}]


def test_ranked_notes_accent_and_case_insensitive():
    hits = rank_notes({"a.md": "Auditoría del sistema"}, "auditoria")
    assert len(hits) == 1
    assert hits[0].path == "a.md"
    assert hits[0].score > 0


def test_ranked_query_metacharacters_are_literal_tokens():
    hits = rank_notes({"a.md": "foo bar", "b.md": "unrelated"}, "[foo(bar*+")
    assert [hit.path for hit in hits] == ["a.md"]


def test_ranked_top_k_orders_by_score_and_breaks_ties_by_path():
    notes = {
        "z.md": "audit audit audit audit audit",
        "b.md": "audit",
        "a.md": "audit",
        "other.md": "nothing",
    }
    hits = rank_notes(notes, "audit", top_k=2)
    assert [hit.path for hit in hits] == ["z.md", "a.md"]
    assert hits[0].score >= hits[1].score


def test_ranked_rejects_nonpositive_top_k():
    with pytest.raises(ValueError, match="top_k"):
        rank_notes({"a.md": "audit"}, "audit", top_k=0)


def test_ranked_cli_json_top_k_and_no_matches(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    for name, content in {
        "a.md": "audit audit audit audit",
        "b.md": "audit audit",
        "c.md": "audit",
    }.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    main(["audit", "--vault", str(tmp_path), "--ranked", "--top-k", "2", "--json"])
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "ok"
    assert len(output["hits"]) == 2
    assert all("score" in hit for hit in output["hits"])
    assert output["hits"][0]["score"] >= output["hits"][1]["score"]

    main(["absent", "--vault", str(tmp_path), "--ranked", "--json"])
    empty = json.loads(capsys.readouterr().out)
    assert empty["status"] == "no_matches"
    assert empty["hits"] == []
    assert "do not infer or fabricate" in empty["hint"]


def test_ranked_vault_skips_empty_malformed_and_unreadable_notes(tmp_path: Path):
    (tmp_path / "empty.md").write_text("", encoding="utf-8")
    (tmp_path / "broken.md").write_text("---\ntitle: broken\naudit", encoding="utf-8")
    (tmp_path / "binary.md").write_bytes(b"\xff\xfe")
    (tmp_path / "good.md").write_text("Auditoría", encoding="utf-8")
    hits = search_vault(tmp_path, "auditoria", ranked=True)
    assert [hit.path for hit in hits] == ["good.md"]
