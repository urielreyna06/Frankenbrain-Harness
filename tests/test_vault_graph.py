"""Tests for src/vault_graph.py (N1 -- deterministic vault knowledge graph).

Contract locked here:

- Nodes are vault-relative POSIX paths; identity is the relpath. Notes in
  dot-directories are *targets only*, never nodes (mirrors ``vault_links``).
- Every edge carries ``provenance: "EXTRACTED"``. There is no inferred pass in
  N1, so ``edges_inferred`` is always 0 by construction.
- Wikilinks/embeds resolve by filename stem against *all* loaded notes
  (dot-dir notes included). ``to`` is ``None`` when the target is missing or
  ambiguous (multiple stems match); the edge is still ``EXTRACTED``.
- ``graph.json`` is byte-deterministic: sorted nodes/edges, sorted keys, no
  timestamps, ``ensure_ascii=False``. Indexing twice yields identical bytes.

Spec: vault ``10_Specs/spec-knowledge-graph.md`` (N1 row).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.vault_graph import (
    build_graph,
    index_vault,
    load_notes,
    main,
    parse_frontmatter,
)

# --- Fixtures copied literally from real vault notes (spec SS6 requirement) ---

#: Literal from 00_System/project-context.md.
PROJECT_CONTEXT = """---
title: Project Context
type: context
tags: [system, context]
---

# Project Context

At-a-glance orientation for re-entering the project. Workflow:
[[spec-project-context]]. Pointers, not restatements.
"""

#: Literal from 00_System/session-pack.md (frontmatter + first body lines).
SESSION_PACK = """---
title: Session Pack
type: pack
tags: [system, pack]
---

# Session Pack

Live operating snapshot. Workflow: [[spec-session-pack]]. Overwritten in place.
"""

#: Literal from 00_System/VAULT_SPEC.md -- no frontmatter at all.
VAULT_SPEC = """# Vault Specification

Schema version: 1

This vault uses a fixed, numbered taxonomy managed by `src/vault_structure.py`.
Operations are additive and non-destructive; existing notes are never modified.

## Canonical folders

- `00_System/`
- `10_Specs/`
- `20_Checkpoints/`
- `30_Skills/`
"""

#: Literal from 30_Skills/agents/planner.md -- block-style frontmatter keys
#: plus a quoted wikilink inside a frontmatter field (``spec: "[[...]]"``).
PLANNER = """---
name: planner
description: Use PROACTIVELY when a request is ambiguous.
tools: Read, Grep, Glob, Bash
model: sonnet
origin: skeleton row in agents-index
spec: "[[spec-coding-standards]]"
tags: [agent, planning]
---
"""

#: Literal text pulled from 00_System/backlog.md -- non-ASCII content.
UNICODE_FRAGMENT = (
    "falta para otro trabajo, (b) delegar tareas mec\u00e1nicas, y (c) a futuro "
    "tener un Vault (markdown + git)"
)


def _write(vault: Path, rel: str, content: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _tree(tmp_path: Path) -> Path:
    """Build a small vault and return its root."""
    vault = tmp_path / "vault"
    _write(vault, "00_System/project-context.md", PROJECT_CONTEXT)
    _write(vault, "00_System/session-pack.md", SESSION_PACK)
    _write(vault, "10_Specs/spec-project-context.md", "# Spec\n\nBody.\n")
    _write(vault, "10_Specs/spec-session-pack.md", "# Spec\n\nBody.\n")
    _write(vault, "10_Specs/spec-knowledge-graph.md", "# Spec\n\nBody.\n")
    _write(vault, "10_Specs/spec-coding-standards.md", "# Spec\n\nBody.\n")
    _write(vault, "00_System/VAULT_SPEC.md", VAULT_SPEC)
    _write(vault, "30_Skills/agents/planner.md", PLANNER)
    return vault


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """A fresh small vault for one test."""
    return _tree(tmp_path)


# --- Frontmatter parsing ------------------------------------------------------


def test_parse_frontmatter_title_type_tags_inline():
    fm = parse_frontmatter(PROJECT_CONTEXT)
    assert fm["title"] == "Project Context"
    assert fm["type"] == "context"
    assert fm["tags"] == ["system", "context"]


def test_parse_frontmatter_tags_block_style():
    fm = parse_frontmatter(PLANNER)
    assert fm["title"] is None
    assert fm["type"] is None
    assert fm["tags"] == ["agent", "planning"]


def test_parse_frontmatter_missing():
    assert parse_frontmatter(VAULT_SPEC) == {
        "title": None,
        "type": None,
        "tags": [],
    }


def test_parse_frontmatter_empty_document():
    assert parse_frontmatter("") == {"title": None, "type": None, "tags": []}


def test_parse_frontmatter_only_fence():
    assert parse_frontmatter("---\n---\n") == {"title": None, "type": None, "tags": []}


# --- Node building -------------------------------------------------------------


def test_node_identity_is_relpath(vault):
    graph = build_graph(load_notes(vault))
    ids = [node["id"] for node in graph["nodes"]]
    assert "00_System/project-context.md" in ids
    assert "30_Skills/agents/planner.md" in ids


def test_nodes_exclude_dot_directories(vault):
    _write(vault, ".claude/private-note.md", "# Hi\n")
    graph = build_graph(load_notes(vault))
    ids = [node["id"] for node in graph["nodes"]]
    assert ".claude/private-note.md" not in ids


def test_nodes_sorted_by_id(vault):
    graph = build_graph(load_notes(vault))
    ids = [node["id"] for node in graph["nodes"]]
    assert ids == sorted(ids)


def test_node_frontmatter_fields(vault):
    graph = build_graph(load_notes(vault))
    by_id = {node["id"]: node for node in graph["nodes"]}
    assert by_id["00_System/project-context.md"]["title"] == "Project Context"
    assert by_id["00_System/project-context.md"]["type"] == "context"
    assert by_id["00_System/project-context.md"]["tags"] == ["system", "context"]
    assert by_id["00_System/VAULT_SPEC.md"]["title"] is None


# --- Edge building -------------------------------------------------------------


def test_edge_wikilink_resolves_by_stem(vault):
    graph = build_graph(load_notes(vault))
    by_from = {e["from"]: e for e in graph["edges"] if e["kind"] == "wikilink"}
    assert by_from["00_System/session-pack.md"]["to"] == (
        "10_Specs/spec-session-pack.md"
    )
    assert by_from["00_System/session-pack.md"]["provenance"] == "EXTRACTED"


def test_edge_provenance_always_extracted(vault):
    graph = build_graph(load_notes(vault))
    assert graph["edges"]
    assert all(edge["provenance"] == "EXTRACTED" for edge in graph["edges"])


def test_edge_wikilink_in_frontmatter_is_extracted(vault):
    graph = build_graph(load_notes(vault))
    planner_edges = [
        e for e in graph["edges"] if e["from"] == "30_Skills/agents/planner.md"
    ]
    assert any(e["to"] == "10_Specs/spec-coding-standards.md" for e in planner_edges)


def test_edge_broken_target_is_none(vault):
    _write(vault, "00_System/dangling.md", "# D\n\nSee [[no-such-note]].\n")
    graph = build_graph(load_notes(vault))
    dangling = [
        e
        for e in graph["edges"]
        if e["from"] == "00_System/dangling.md" and e["to"] is None
    ]
    assert dangling
    assert dangling[0]["target"] == "no-such-note"


def test_edge_ambiguous_stem_is_none(vault):
    _write(vault, "a/README.md", "# A\n\nSee [[dup]]\n")
    _write(vault, "b/README.md", "# B\n")
    _write(vault, "x/dup.md", "# D1\n")
    _write(vault, "y/dup.md", "# D2\n")
    graph = build_graph(load_notes(vault))
    edges = [e for e in graph["edges"] if e["to"] is None]
    assert any(e["target"] == "dup" for e in edges)


def test_edge_dot_dir_target_resolves(vault):
    _write(vault, ".claude/hidden.md", "# H\n")
    _write(vault, "00_System/ref.md", "See [[hidden]]\n")
    graph = build_graph(load_notes(vault))
    ref = [e for e in graph["edges"] if e["from"] == "00_System/ref.md"]
    assert ref
    assert ref[0]["to"] == ".claude/hidden.md"


def test_edge_embed_kind(vault):
    _write(vault, "10_Specs/spec-embed.md", "# E\n\n![[project-context]]\n")
    graph = build_graph(load_notes(vault))
    embeds = [e for e in graph["edges"] if e["kind"] == "embed"]
    assert any(e["to"] == "00_System/project-context.md" for e in embeds)


def test_edges_sorted_stably(vault):
    graph = build_graph(load_notes(vault))
    edges = [(e["from"], e["to"], e["kind"], e["target"]) for e in graph["edges"]]
    assert edges == sorted(edges)


def test_edges_exclude_code_blocks_and_spans(vault):
    _write(
        vault,
        "00_System/code.md",
        "# C\n\n```\n[[spec-project-context]]\n```\n\n`[[spec-session-pack]]`\n",
    )
    graph = build_graph(load_notes(vault))
    code_edges = [e for e in graph["edges"] if e["from"] == "00_System/code.md"]
    assert code_edges == []


def test_edge_strips_alias_and_heading(vault):
    _write(
        vault,
        "00_System/alias.md",
        "# A\n\n[[project-context|Read me]] and [[project-context#Header]]\n",
    )
    graph = build_graph(load_notes(vault))
    edges = [e for e in graph["edges"] if e["from"] == "00_System/alias.md"]
    assert len(edges) == 1
    assert edges[0]["to"] == "00_System/project-context.md"


# --- Determinism ---------------------------------------------------------------


def test_index_twice_is_byte_identical(tmp_path):
    vault = _tree(tmp_path)
    first = index_vault(vault, out=tmp_path / "a.json", telemetry=None)
    second = index_vault(vault, out=tmp_path / "b.json", telemetry=None)
    assert first == second
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()


def test_graph_has_no_timestamp(vault):
    graph = build_graph(load_notes(vault))
    assert "timestamp" not in json.dumps(graph)


def test_rebuild_after_delete_is_identical(tmp_path):
    vault = _tree(tmp_path)
    out = tmp_path / "graph.json"
    index_vault(vault, out=out, telemetry=None)
    original = out.read_bytes()
    out.unlink()
    index_vault(vault, out=out, telemetry=None)
    assert out.read_bytes() == original


def test_hash_is_stable(tmp_path):
    vault = _tree(tmp_path)
    out = tmp_path / "graph.json"
    index_vault(vault, out=out, telemetry=None)
    h1 = hashlib.sha256(out.read_bytes()).hexdigest()
    out.unlink()
    index_vault(vault, out=out, telemetry=None)
    assert hashlib.sha256(out.read_bytes()).hexdigest() == h1


# --- Summary / counts ----------------------------------------------------------


def test_summary_counts_match_build(tmp_path):
    vault = _tree(tmp_path)
    graph = build_graph(load_notes(vault))
    summary = graph["summary"]
    assert summary["nodes"] == len(graph["nodes"])
    assert summary["edges"] == len(graph["edges"])
    assert summary["edges_extracted"] == summary["edges"]
    assert summary["edges_inferred"] == 0


# --- Telemetry -----------------------------------------------------------------


def test_telemetry_emits_started_and_finished(tmp_path):
    vault = _tree(tmp_path)
    log = tmp_path / "telemetry.jsonl"
    index_vault(vault, out=tmp_path / "graph.json", telemetry=log)
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    started = json.loads(lines[0])
    finished = json.loads(lines[1])
    assert started["event_type"] == "graph_index_started"
    assert finished["event_type"] == "graph_index_finished"
    payload = finished["payload"]
    assert payload["nodes"] > 0
    assert payload["edges"] >= 0
    assert payload["edges_inferred"] == 0


def test_telemetry_none_writes_nothing(tmp_path):
    vault = _tree(tmp_path)
    log = tmp_path / "telemetry.jsonl"
    index_vault(vault, out=tmp_path / "graph.json", telemetry=None)
    assert not log.exists()


# --- Errors --------------------------------------------------------------------


def test_missing_root_is_error(tmp_path, capsys):
    missing = tmp_path / "missing"
    code = main(["--vault", str(missing)])
    assert code != 0
    assert "does not exist" in capsys.readouterr().err


def test_root_as_file_is_error(tmp_path, capsys):
    f = tmp_path / "file"
    f.write_text("x", encoding="utf-8")
    code = main(["--vault", str(f)])
    assert code != 0
    assert "not a directory" in capsys.readouterr().err


def test_max_nodes_budget_is_explicit_error(tmp_path):
    vault = _tree(tmp_path)
    with pytest.raises(ValueError, match="budget exceeded"):
        index_vault(vault, out=tmp_path / "graph.json", telemetry=None, max_nodes=1)


# --- Help / CLI ----------------------------------------------------------------


def test_cli_default_output_path(tmp_path):
    vault = _tree(tmp_path)
    index_vault(vault, out=None, telemetry=None)
    assert (vault / ".frankenbrain" / "graph.json").is_file()
