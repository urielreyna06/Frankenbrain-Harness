"""RED tests for src/graph_freshness.py (graph freshness gate).

Contract under test:

- ``check_freshness(vault, graph_path) -> FreshnessResult`` classifies
  ``graph.json`` into one of four states: ``fresh`` / ``stale`` / ``missing`` /
  ``corrupt``. Pure read-only classifier -- it never writes anything.
- ``missing``: the graph path does not exist or cannot be read.
- ``corrupt``: the graph is not valid JSON, does not match the N1 schema, or
  freshness could not be measured with sufficient evidence (e.g. the vault has
  no notes to compare against).
- ``stale``: at least one vault note (any note, including dot-directory notes,
  since those are valid edge targets in ``vault_graph``) has an mtime newer
  than ``graph.json``'s, or the graph's node count does not match a fresh
  count of eligible nodes (``vault_graph.node_ids``).
- ``fresh`` only when the graph parsed and both the mtime and node-count
  measurements completed and agree with the vault's current state. Never
  returned when measurement was incomplete.

These tests are RED by design: ``src/graph_freshness.py`` does not exist yet,
so pytest fails at collection with ImportError. No stub is provided.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from src.graph_freshness import check_freshness

# --- Fixtures -------------------------------------------------------------


def _write_note(vault: Path, relpath: str, content: str = "# note\n") -> Path:
    path = vault / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _write_graph(path: Path, node_relpaths: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    graph = {
        "schema_version": 1,
        "nodes": [
            {
                "id": rel,
                "stem": Path(rel).stem,
                "title": None,
                "type": None,
                "tags": [],
            }
            for rel in node_relpaths
        ],
        "edges": [],
        "summary": {
            "nodes": len(node_relpaths),
            "edges": 0,
            "edges_extracted": 0,
            "edges_inferred": 0,
        },
    }
    path.write_text(json.dumps(graph, sort_keys=True), encoding="utf-8")


# --- fresh ------------------------------------------------------------------


def test_fresh_graph_with_matching_mtime_and_counts_is_fresh(tmp_path):
    vault = tmp_path / "vault"
    _write_note(vault, "a.md")
    graph_path = vault / ".frankenbrain" / "graph.json"
    _write_graph(graph_path, ["a.md"])
    future = time.time() + 10
    os.utime(graph_path, (future, future))

    result = check_freshness(vault, graph_path)

    assert result.status == "fresh"


# --- stale --------------------------------------------------------------------


def test_note_newer_than_graph_is_stale(tmp_path):
    vault = tmp_path / "vault"
    graph_path = vault / ".frankenbrain" / "graph.json"
    _write_graph(graph_path, ["a.md"])
    past = time.time() - 100
    os.utime(graph_path, (past, past))
    _write_note(vault, "a.md")  # written after backdating graph -> newer mtime

    result = check_freshness(vault, graph_path)

    assert result.status == "stale"


def test_node_count_mismatch_despite_fresher_graph_is_stale(tmp_path):
    vault = tmp_path / "vault"
    _write_note(vault, "a.md")
    _write_note(vault, "b.md")
    graph_path = vault / ".frankenbrain" / "graph.json"
    _write_graph(graph_path, ["a.md"])  # graph only knows about 1 of 2 notes
    future = time.time() + 10
    os.utime(graph_path, (future, future))

    result = check_freshness(vault, graph_path)

    assert result.status == "stale"


# --- missing --------------------------------------------------------------------


def test_missing_graph_file_is_missing(tmp_path):
    vault = tmp_path / "vault"
    _write_note(vault, "a.md")
    graph_path = vault / ".frankenbrain" / "graph.json"

    result = check_freshness(vault, graph_path)

    assert result.status == "missing"


# --- corrupt --------------------------------------------------------------------


def test_invalid_json_is_corrupt(tmp_path):
    vault = tmp_path / "vault"
    _write_note(vault, "a.md")
    graph_path = vault / ".frankenbrain" / "graph.json"
    graph_path.parent.mkdir(parents=True, exist_ok=True)
    graph_path.write_text("{ not valid json", encoding="utf-8")

    result = check_freshness(vault, graph_path)

    assert result.status == "corrupt"


def test_valid_json_invalid_schema_is_corrupt(tmp_path):
    vault = tmp_path / "vault"
    _write_note(vault, "a.md")
    graph_path = vault / ".frankenbrain" / "graph.json"
    graph_path.parent.mkdir(parents=True, exist_ok=True)
    graph_path.write_text(json.dumps({"schema_version": 1}), encoding="utf-8")

    result = check_freshness(vault, graph_path)

    assert result.status == "corrupt"


def test_empty_vault_never_reports_fresh(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir(parents=True)
    graph_path = vault / ".frankenbrain" / "graph.json"
    _write_graph(graph_path, [])

    result = check_freshness(vault, graph_path)

    assert result.status != "fresh"


# --- read-only ------------------------------------------------------------------


def test_checker_never_modifies_markdown_notes(tmp_path):
    vault = tmp_path / "vault"
    note_path = _write_note(vault, "a.md", "original content\n")
    graph_path = vault / ".frankenbrain" / "graph.json"
    _write_graph(graph_path, ["a.md"])
    future = time.time() + 10
    os.utime(graph_path, (future, future))
    before_content = note_path.read_text(encoding="utf-8")
    before_mtime = note_path.stat().st_mtime

    check_freshness(vault, graph_path)

    assert note_path.read_text(encoding="utf-8") == before_content
    assert note_path.stat().st_mtime == before_mtime
