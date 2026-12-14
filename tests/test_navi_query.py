"""Tests for src/navi_query.py (N2 -- deterministic graph query bridge).

Contract locked here:

- Queries answer from ``graph.json`` alone; the vault is never re-read.
- Edge ``resolution`` is ``resolved`` (``to`` set), ``unresolved`` (``to`` null
  and <2 node stems match), or ``ambiguous`` (``to`` null and >=2 node stems
  match); ambiguous edges carry ``candidates``.
- ``path`` traverses resolved edges only, is bounded by depth/nodes, returns
  *all* shortest paths (the spec defines no tie-break, so no arbitrary pick),
  and reports ``found: false`` explicitly.
- Every relation preserves ``provenance: EXTRACTED``; nothing is ``INFERRED``.
- Query output is deterministic and contains no timestamps.

Fixtures are built with ``vault_graph.build_graph`` -- the real N1 producer --
so they always match the real ``graph.json`` schema.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from src.navi_query import (
    GraphMissingError,
    GraphQueryError,
    InvalidQueryError,
    JsonInvalidError,
    LimitExceededError,
    NodeNotFoundError,
    SchemaInvalidError,
    explain,
    load_graph,
    main,
    neighbors,
    path,
)
from src.vault_graph import build_graph
from src._vault import load_notes


def _write(vault: Path, rel: str, content: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _graph(tmp_path: Path, notes: dict[str, str]) -> Path:
    """Build a vault with *notes*, index it with the real N1 producer, write
    graph.json, and return the graph path."""
    vault = tmp_path / "vault"
    for rel, content in notes.items():
        _write(vault, rel, content)
    data = build_graph(load_notes(vault))
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(
        json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return graph_path


BASIC = {
    "00_System/a.md": "---\ntitle: A\ntype: system\ntags: [x]\n---\n\nSee [[b]]\n",
    "00_System/b.md": "---\ntitle: B\ntype: system\ntags: [y]\n---\n\nSee [[c]]\n",
    "00_System/c.md": "---\ntitle: C\ntype: system\ntags: [z]\n---\n\nBody.\n",
    "00_System/isolated.md": "---\ntitle: Isolated\ntype: system\n---\n\nNo links.\n",
}


@pytest.fixture
def basic_graph(tmp_path: Path) -> Path:
    return _graph(tmp_path, BASIC)


@pytest.fixture
def basic_data(basic_graph: Path) -> dict:
    return json.loads(basic_graph.read_text(encoding="utf-8"))


# --- neighbors -----------------------------------------------------------------


def test_neighbors_no_neighbors(basic_graph):
    g = load_graph(basic_graph)
    assert neighbors(g, "00_System/isolated.md") == []


def test_neighbors_one_neighbor(basic_graph):
    g = load_graph(basic_graph)
    result = neighbors(g, "00_System/a.md")
    assert len(result) == 1
    item = result[0]
    assert item["to"] == "00_System/b.md"
    assert item["direction"] == "outgoing"
    assert item["resolution"] == "resolved"
    assert item["provenance"] == "EXTRACTED"


def test_neighbors_multiple_stable_order(basic_graph):
    g = load_graph(basic_graph)
    first = neighbors(g, "00_System/b.md")
    second = neighbors(g, "00_System/b.md")
    assert first == second
    assert len(first) == 2
    directions = [item["direction"] for item in first]
    assert directions == sorted(directions)


def test_neighbors_unknown_node(basic_graph):
    g = load_graph(basic_graph)
    with pytest.raises(NodeNotFoundError):
        neighbors(g, "00_System/zzz.md")


# --- path -----------------------------------------------------------------------


def test_path_direct(basic_graph):
    g = load_graph(basic_graph)
    result = path(g, "00_System/a.md", "00_System/b.md")
    assert result["found"] is True
    assert result["depth"] == 1
    assert ["00_System/a.md", "00_System/b.md"] in result["paths"]


def test_path_multi_hop(basic_graph):
    g = load_graph(basic_graph)
    result = path(g, "00_System/a.md", "00_System/c.md")
    assert result["found"] is True
    assert result["depth"] == 2
    assert ["00_System/a.md", "00_System/b.md", "00_System/c.md"] in result["paths"]


def test_path_not_found(basic_graph):
    g = load_graph(basic_graph)
    result = path(g, "00_System/a.md", "00_System/isolated.md")
    assert result["found"] is False
    assert result["paths"] == []
    assert result["depth"] is None


def test_path_cycle_terminates(tmp_path):
    notes = {
        "a.md": "[[b]]\n",
        "b.md": "[[c]]\n",
        "c.md": "[[a]]\n",
        "t.md": "[[b]]\n",
    }
    g = load_graph(_graph(tmp_path, notes))
    result = path(g, "a.md", "t.md")
    assert result["found"] is False
    assert result["paths"] == []


def test_path_depth_limit(tmp_path):
    notes = {
        "a.md": "[[b]]\n",
        "b.md": "[[c]]\n",
        "c.md": "[[d]]\n",
        "d.md": "[[e]]\n",
        "e.md": "Body.\n",
    }
    g = load_graph(_graph(tmp_path, notes))
    with pytest.raises(LimitExceededError, match="depth"):
        path(g, "a.md", "e.md", max_depth=2)


def test_path_node_limit(tmp_path):
    notes = {
        "a.md": "[[b]]\n",
        "b.md": "[[c]]\n",
        "c.md": "[[d]]\n",
        "d.md": "[[e]]\n",
        "e.md": "Body.\n",
    }
    g = load_graph(_graph(tmp_path, notes))
    with pytest.raises(LimitExceededError, match="nodes"):
        path(g, "a.md", "e.md", max_nodes=3)


def test_path_all_shortest_paths_returned(tmp_path):
    notes = {
        "a.md": "[[b]]\n[[c]]\n",
        "b.md": "[[d]]\n",
        "c.md": "[[d]]\n",
        "d.md": "Body.\n",
    }
    g = load_graph(_graph(tmp_path, notes))
    result = path(g, "a.md", "d.md")
    assert result["found"] is True
    assert result["depth"] == 2
    assert ["a.md", "b.md", "d.md"] in result["paths"]
    assert ["a.md", "c.md", "d.md"] in result["paths"]
    assert result["multiple_paths"] is True


# --- ambiguous / broken edges ---------------------------------------------------


def test_edge_to_null_is_unresolved(tmp_path):
    notes = {"l.md": "See [[missing-note]]\n"}
    g = load_graph(_graph(tmp_path, notes))
    result = neighbors(g, "l.md")
    assert len(result) == 1
    assert result[0]["to"] is None
    assert result[0]["resolution"] == "unresolved"
    assert result[0]["candidates"] == []


def test_edge_ambiguous_has_candidates(tmp_path):
    notes = {
        "x/dup.md": "# D1\n",
        "y/dup.md": "# D2\n",
        "link.md": "See [[dup]]\n",
    }
    g = load_graph(_graph(tmp_path, notes))
    result = neighbors(g, "link.md")
    assert len(result) == 1
    item = result[0]
    assert item["to"] is None
    assert item["resolution"] == "ambiguous"
    assert item["candidates"] == ["x/dup.md", "y/dup.md"]


def test_path_does_not_traverse_null_edges(tmp_path):
    notes = {
        "link.md": "[[missing-note]]\n",
        "target.md": "Body.\n",
    }
    g = load_graph(_graph(tmp_path, notes))
    result = path(g, "link.md", "target.md")
    assert result["found"] is False


# --- explain --------------------------------------------------------------------


def test_explain_existing_node(basic_graph):
    g = load_graph(basic_graph)
    result = explain(g, "00_System/b.md")
    assert result["node"]["id"] == "00_System/b.md"
    assert result["node"]["title"] == "B"
    assert result["summary"]["outgoing"] == 1
    assert result["summary"]["incoming"] == 1
    assert all(r["provenance"] == "EXTRACTED" for r in result["relations"])


def test_explain_unknown_node(basic_graph):
    g = load_graph(basic_graph)
    with pytest.raises(NodeNotFoundError):
        explain(g, "00_System/zzz.md")


# --- provenance -----------------------------------------------------------------


def test_provenance_is_preserved(basic_graph):
    g = load_graph(basic_graph)
    for node_id in ("00_System/a.md", "00_System/b.md", "00_System/c.md"):
        for item in neighbors(g, node_id):
            assert item["provenance"] == "EXTRACTED"


def test_no_inferred_edges(basic_data):
    for edge in basic_data["edges"]:
        assert edge["provenance"] == "EXTRACTED"
        assert edge["provenance"] != "INFERRED"


# --- determinism ----------------------------------------------------------------


def test_results_deterministic(basic_graph):
    g = load_graph(basic_graph)
    first = json.dumps(neighbors(g, "00_System/b.md"), sort_keys=True)
    second = json.dumps(neighbors(g, "00_System/b.md"), sort_keys=True)
    assert first == second
    assert "timestamp" not in first


# --- errors ---------------------------------------------------------------------


def test_json_invalid(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text("{ not json", encoding="utf-8")
    with pytest.raises(JsonInvalidError):
        load_graph(p)


def test_schema_version_incompatible(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text('{"schema_version": 99, "nodes": [], "edges": []}', encoding="utf-8")
    with pytest.raises(SchemaInvalidError):
        load_graph(p)


def test_schema_missing_edges(tmp_path):
    p = tmp_path / "graph.json"
    p.write_text('{"schema_version": 1, "nodes": []}', encoding="utf-8")
    with pytest.raises(SchemaInvalidError):
        load_graph(p)


def test_graph_file_missing(tmp_path):
    with pytest.raises(GraphMissingError):
        load_graph(tmp_path / "graph.json")


def test_empty_node_identifier(basic_graph):
    g = load_graph(basic_graph)
    with pytest.raises(InvalidQueryError):
        neighbors(g, "")


def test_whitespace_node_identifier(basic_graph):
    g = load_graph(basic_graph)
    with pytest.raises(InvalidQueryError):
        neighbors(g, "   ")


# --- read-only ------------------------------------------------------------------


def test_input_file_unchanged(basic_graph):
    original = basic_graph.read_bytes()
    g = load_graph(basic_graph)
    neighbors(g, "00_System/a.md")
    path(g, "00_System/a.md", "00_System/c.md")
    explain(g, "00_System/b.md")
    assert basic_graph.read_bytes() == original


# --- telemetry ------------------------------------------------------------------


def test_telemetry_enabled(tmp_path):
    graph_path = _graph(tmp_path, BASIC)
    log = tmp_path / "telemetry.jsonl"
    code = main(
        [
            "--graph",
            str(graph_path),
            "--telemetry",
            str(log),
            "neighbors",
            "00_System/a.md",
        ]
    )
    assert code == 0
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    started = json.loads(lines[0])
    finished = json.loads(lines[1])
    assert started["event_type"] == "graph_query_started"
    assert finished["event_type"] == "graph_query_finished"
    assert finished["payload"]["query_type"] == "neighbors"


def test_telemetry_disabled(tmp_path):
    graph_path = _graph(tmp_path, BASIC)
    log = tmp_path / "telemetry.jsonl"
    code = main(
        ["--graph", str(graph_path), "--no-telemetry", "neighbors", "00_System/a.md"]
    )
    assert code == 0
    assert not log.exists()


def test_telemetry_error_is_nonzero(tmp_path):
    graph_path = _graph(tmp_path, BASIC)
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    bad_log = blocker / "events.jsonl"
    code = main(
        [
            "--graph",
            str(graph_path),
            "--telemetry",
            str(bad_log),
            "neighbors",
            "00_System/a.md",
        ]
    )
    assert code != 0


# --- CLI subcommands ------------------------------------------------------------


def test_cli_path_subcommand(tmp_path, capsys):
    graph_path = _graph(tmp_path, BASIC)
    code = main(
        [
            "--graph",
            str(graph_path),
            "--no-telemetry",
            "path",
            "00_System/a.md",
            "00_System/c.md",
        ]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["found"] is True
    assert out["depth"] == 2


def test_cli_explain_subcommand(tmp_path, capsys):
    graph_path = _graph(tmp_path, BASIC)
    code = main(
        ["--graph", str(graph_path), "--no-telemetry", "explain", "00_System/a.md"]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["node"]["id"] == "00_System/a.md"


def test_cli_node_not_found_nonzero(tmp_path, capsys):
    graph_path = _graph(tmp_path, BASIC)
    code = main(
        ["--graph", str(graph_path), "--no-telemetry", "neighbors", "00_System/zzz.md"]
    )
    assert code != 0
    assert "not found" in capsys.readouterr().err


def test_cli_missing_graph_nonzero(tmp_path, capsys):
    code = main(
        ["--graph", str(tmp_path / "graph.json"), "--no-telemetry", "neighbors", "a.md"]
    )
    assert code != 0


# --- freshness gate (T09 / M05 / TD13) ----------------------------------------


def _stale_graph(tmp_path: Path) -> tuple[Path, Path]:
    """A vault whose graph.json is stale (a note is newer than the graph)."""
    vault = tmp_path / "vault"
    _write(vault, "00_System/a.md", "See [[b]]\n")
    _write(vault, "00_System/b.md", "Body.\n")
    data = build_graph(load_notes(vault))
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    past = time.time() - 100
    os.utime(graph_path, (past, past))
    _write(vault, "00_System/c.md", "New note.\n")
    return vault, graph_path


def test_cli_freshness_gate_rejects_stale(tmp_path, capsys):
    """T09: with --vault, a stale graph is refused (exit 10) instead of being
    queried silently."""
    vault, graph_path = _stale_graph(tmp_path)

    code = main(
        [
            "--graph",
            str(graph_path),
            "--vault",
            str(vault),
            "--no-telemetry",
            "neighbors",
            "00_System/a.md",
        ]
    )
    captured = capsys.readouterr()

    assert code == 10
    assert captured.out == ""
    assert "stale" in captured.err


def test_cli_freshness_gate_allows_fresh(tmp_path, capsys):
    """T09: with --vault, a fresh graph is queried normally."""
    vault = tmp_path / "vault"
    _write(vault, "00_System/a.md", "See [[b]]\n")
    _write(vault, "00_System/b.md", "Body.\n")
    data = build_graph(load_notes(vault))
    graph_path = tmp_path / "graph.json"
    graph_path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    future = time.time() + 10
    os.utime(graph_path, (future, future))

    code = main(
        [
            "--graph",
            str(graph_path),
            "--vault",
            str(vault),
            "--no-telemetry",
            "neighbors",
            "00_System/a.md",
        ]
    )

    assert code == 0


def test_cli_without_vault_skips_freshness_gate(tmp_path, capsys):
    """T09: without --vault the reader stays pure -- a stale graph is still
    queried (backward compatible; freshness is opt-in via --vault)."""
    vault, graph_path = _stale_graph(tmp_path)

    code = main(
        ["--graph", str(graph_path), "--no-telemetry", "neighbors", "00_System/a.md"]
    )

    assert code == 0
