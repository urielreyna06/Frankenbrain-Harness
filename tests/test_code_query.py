"""Tests for src/code_query.py (T24 -- second consumer of the N4 code graph).

Contract locked here:

- ``load_code_graph`` reads a ``code_graph.json`` document (``kind:
  "code_graph"``): node ``id``/``module`` non-empty and unique, node ``kind``
  in ``module``/``test``; edge ``from``/``to``/``target``/``kind``/
  ``provenance`` non-empty, edge ``kind`` in ``import``/``test-covers``.
  Reuses the N2 error classes (``GraphMissingError``/``JsonInvalidError``/
  ``SchemaInvalidError``).
- Queries answer from ``code_graph.json`` alone; the repo is never re-read.
  Node identifiers resolve by exact relpath id or by dotted module name.
- ``imports`` = outgoing ``import`` edges; ``imported_by`` = incoming
  ``import`` edges; ``tests`` = incoming ``test-covers`` edges (the T26 need:
  "que tests ejercitan X"); ``covers`` = outgoing ``test-covers`` edges.
- ``explain`` returns the node plus all four neighborhoods and a summary.
- Query output is deterministic and contains no timestamps.

Fixtures are copied literally from the real ``code_graph.json`` node/edge
shapes (spec SS6 requirement).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.code_query import (
    GraphMissingError,
    JsonInvalidError,
    SchemaInvalidError,
    covers,
    explain,
    imported_by,
    imports,
    load_code_graph,
    main,
    covering_tests,
)
from src.navi_query import InvalidQueryError, NodeNotFoundError

# --- Fixtures copied literally from the real code_graph.json (spec SS6) --------

#: Literal nodes from /mnt/a/dev/frankenbrain/.frankenbrain/code_graph.json.
REAL_CODE_NODES = [
    {"id": "src/__init__.py", "kind": "module", "module": "src"},
    {"id": "src/_vault.py", "kind": "module", "module": "src._vault"},
    {"id": "src/telemetry.py", "kind": "module", "module": "src.telemetry"},
    {"id": "src/vault_lock.py", "kind": "module", "module": "src.vault_lock"},
    {"id": "src/vault_graph.py", "kind": "module", "module": "src.vault_graph"},
    {
        "id": "tests/test_vault_graph.py",
        "kind": "test",
        "module": "tests.test_vault_graph",
    },
]

#: Literal edges from /mnt/a/dev/frankenbrain/.frankenbrain/code_graph.json.
REAL_CODE_EDGES = [
    {
        "from": "src/_vault.py",
        "kind": "import",
        "provenance": "EXTRACTED",
        "target": "src.telemetry",
        "to": "src/telemetry.py",
    },
    {
        "from": "src/_vault.py",
        "kind": "import",
        "provenance": "EXTRACTED",
        "target": "src.vault_lock",
        "to": "src/vault_lock.py",
    },
    {
        "from": "src/vault_graph.py",
        "kind": "import",
        "provenance": "EXTRACTED",
        "target": "src._vault",
        "to": "src/_vault.py",
    },
    {
        "from": "tests/test_vault_graph.py",
        "kind": "test-covers",
        "provenance": "EXTRACTED",
        "target": "src.vault_graph",
        "to": "src/vault_graph.py",
    },
]


def _graph_doc(nodes: list[dict], edges: list[dict]) -> dict:
    return {
        "schema_version": 1,
        "kind": "code_graph",
        "nodes": nodes,
        "edges": edges,
        "summary": {
            "nodes": len(nodes),
            "edges": len(edges),
            "edges_extracted": len(edges),
            "edges_inferred": 0,
        },
    }


def _write_graph(tmp_path: Path, doc: dict) -> Path:
    path = tmp_path / "code_graph.json"
    path.write_text(
        json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def code_graph() -> dict:
    return _graph_doc(REAL_CODE_NODES, REAL_CODE_EDGES)


@pytest.fixture
def code_graph_path(tmp_path: Path, code_graph: dict) -> Path:
    return _write_graph(tmp_path, code_graph)


# --- load_code_graph ------------------------------------------------------------


def test_load_accepts_real_code_graph(code_graph_path):
    doc = load_code_graph(code_graph_path)
    assert doc["kind"] == "code_graph"
    assert len(doc["nodes"]) == 6
    assert len(doc["edges"]) == 4


def test_load_missing_graph(tmp_path):
    with pytest.raises(GraphMissingError):
        load_code_graph(tmp_path / "code_graph.json")


def test_load_invalid_json(tmp_path):
    path = tmp_path / "code_graph.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(JsonInvalidError):
        load_code_graph(path)


def test_load_wrong_kind(tmp_path):
    doc = {
        "schema_version": 1,
        "kind": "graph",
        "nodes": [],
        "edges": [],
        "summary": {},
    }
    path = _write_graph(tmp_path, doc)
    with pytest.raises(SchemaInvalidError):
        load_code_graph(path)


def test_load_node_without_module(tmp_path):
    doc = _graph_doc([{"id": "src/a.py", "kind": "module"}], [])
    path = _write_graph(tmp_path, doc)
    with pytest.raises(SchemaInvalidError):
        load_code_graph(path)


def test_load_bad_node_kind(tmp_path):
    doc = _graph_doc([{"id": "src/a.py", "kind": "bogus", "module": "src.a"}], [])
    path = _write_graph(tmp_path, doc)
    with pytest.raises(SchemaInvalidError):
        load_code_graph(path)


def test_load_bad_edge_kind(tmp_path):
    doc = _graph_doc(
        REAL_CODE_NODES,
        [
            {
                "from": "src/a.py",
                "kind": "wikilink",
                "provenance": "EXTRACTED",
                "target": "x",
                "to": "src/b.py",
            }
        ],
    )
    path = _write_graph(tmp_path, doc)
    with pytest.raises(SchemaInvalidError):
        load_code_graph(path)


# --- imports --------------------------------------------------------------------


def test_imports_by_relpath(code_graph):
    result = imports(code_graph, "src/_vault.py")
    assert [e["to"] for e in result] == ["src/telemetry.py", "src/vault_lock.py"]
    assert all(e["kind"] == "import" for e in result)
    assert all(e["provenance"] == "EXTRACTED" for e in result)


def test_imports_by_module_name(code_graph):
    result = imports(code_graph, "src._vault")
    assert [e["to"] for e in result] == ["src/telemetry.py", "src/vault_lock.py"]


def test_imports_none(code_graph):
    assert imports(code_graph, "src/telemetry.py") == []


def test_imports_unknown_node(code_graph):
    with pytest.raises(NodeNotFoundError):
        imports(code_graph, "src/does_not_exist.py")


def test_imports_empty_identifier(code_graph):
    with pytest.raises(InvalidQueryError):
        imports(code_graph, "   ")


# --- imported_by ----------------------------------------------------------------


def test_imported_by(code_graph):
    result = imported_by(code_graph, "src/_vault.py")
    assert [e["from"] for e in result] == ["src/vault_graph.py"]


def test_imported_by_module_name(code_graph):
    result = imported_by(code_graph, "src._vault")
    assert [e["from"] for e in result] == ["src/vault_graph.py"]


# --- tests (T26 need: que tests ejercitan X) ------------------------------------


def test_tests_exercising_module(code_graph):
    result = covering_tests(code_graph, "src/vault_graph.py")
    assert [e["from"] for e in result] == ["tests/test_vault_graph.py"]
    assert all(e["kind"] == "test-covers" for e in result)


def test_tests_none_for_untested_module(code_graph):
    assert covering_tests(code_graph, "src/telemetry.py") == []


# --- covers ---------------------------------------------------------------------


def test_covers(code_graph):
    result = covers(code_graph, "tests/test_vault_graph.py")
    assert [e["to"] for e in result] == ["src/vault_graph.py"]
    assert all(e["kind"] == "test-covers" for e in result)


def test_covers_none_for_module(code_graph):
    assert covers(code_graph, "src/_vault.py") == []


# --- explain --------------------------------------------------------------------


def test_explain_full_neighborhood(code_graph):
    result = explain(code_graph, "src/vault_graph.py")
    assert result["node"]["id"] == "src/vault_graph.py"
    assert result["node"]["module"] == "src.vault_graph"
    assert [e["to"] for e in result["imports"]] == ["src/_vault.py"]
    assert [e["from"] for e in result["tests"]] == ["tests/test_vault_graph.py"]
    assert result["summary"]["imports"] == 1
    assert result["summary"]["imported_by"] == 0
    assert result["summary"]["tests"] == 1
    assert result["summary"]["covers"] == 0


# --- determinism ----------------------------------------------------------------


def test_results_deterministic(code_graph):
    first = json.dumps(imports(code_graph, "src/_vault.py"), sort_keys=True)
    second = json.dumps(imports(code_graph, "src/_vault.py"), sort_keys=True)
    assert first == second
    assert "timestamp" not in first


def test_input_file_unchanged(code_graph_path):
    original = code_graph_path.read_bytes()
    doc = load_code_graph(code_graph_path)
    imports(doc, "src/_vault.py")
    covering_tests(doc, "src/vault_graph.py")
    explain(doc, "src/vault_graph.py")
    assert code_graph_path.read_bytes() == original


# --- CLI ------------------------------------------------------------------------


def test_cli_imports(code_graph_path, capsys):
    code = main(
        ["--graph", str(code_graph_path), "--no-telemetry", "imports", "src/_vault.py"]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert [e["to"] for e in out] == ["src/telemetry.py", "src/vault_lock.py"]


def test_cli_tests(code_graph_path, capsys):
    code = main(
        [
            "--graph",
            str(code_graph_path),
            "--no-telemetry",
            "tests",
            "src/vault_graph.py",
        ]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert [e["from"] for e in out] == ["tests/test_vault_graph.py"]


def test_cli_explain(code_graph_path, capsys):
    code = main(
        [
            "--graph",
            str(code_graph_path),
            "--no-telemetry",
            "explain",
            "src.vault_graph",
        ]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["node"]["id"] == "src/vault_graph.py"


def test_cli_node_not_found_nonzero(code_graph_path, capsys):
    code = main(
        ["--graph", str(code_graph_path), "--no-telemetry", "imports", "src/zzz.py"]
    )
    assert code != 0
    assert "not found" in capsys.readouterr().err


def test_cli_missing_graph_nonzero(tmp_path, capsys):
    code = main(
        [
            "--graph",
            str(tmp_path / "code_graph.json"),
            "--no-telemetry",
            "imports",
            "src/a.py",
        ]
    )
    assert code == 3
    assert "graph_missing" in capsys.readouterr().err


def test_cli_invalid_json_nonzero(tmp_path, capsys):
    path = tmp_path / "code_graph.json"
    path.write_text("{ not json", encoding="utf-8")
    code = main(["--graph", str(path), "--no-telemetry", "imports", "src/a.py"])
    assert code == 4
    assert "json_invalid" in capsys.readouterr().err


def test_cli_schema_invalid_nonzero(tmp_path, capsys):
    path = _write_graph(
        tmp_path,
        {"schema_version": 1, "kind": "graph", "nodes": [], "edges": [], "summary": {}},
    )
    code = main(["--graph", str(path), "--no-telemetry", "imports", "src/a.py"])
    assert code == 5
    assert "schema_invalid" in capsys.readouterr().err


def test_cli_telemetry_events(code_graph_path, tmp_path):
    log = tmp_path / "telemetry.jsonl"
    code = main(
        [
            "--graph",
            str(code_graph_path),
            "--telemetry",
            str(log),
            "imports",
            "src/_vault.py",
        ]
    )
    assert code == 0
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["event_type"] == "code_query_started"
    assert json.loads(lines[1])["event_type"] == "code_query_finished"


def test_graph_with_call_edges_stays_queryable():
    """D112: code_graph now emits function/method nodes and defines/calls
    edges; code_query must accept them and keep resolving module names."""
    from src.code_graph import build_code_graph
    from src.code_query import validate_schema

    graph = build_code_graph(
        {
            "src/a.py": "from src import b\n\ndef run():\n    return b.helper()\n",
            "src/b.py": "def helper():\n    return 1\n",
        }
    )
    assert {n["kind"] for n in graph["nodes"]} >= {"module", "function"}
    validate_schema(graph)
    assert [e["to"] for e in imports(graph, "src.a")] == ["src/b.py"]
