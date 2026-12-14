"""Tests for src/navi_render.py (N5 -- deterministic graph report + Canvas).

Contract locked here:

- ``load_graph_document`` accepts both the N1 vault graph (``graph.json``) and
  the N4 code graph (``code_graph.json``): top-level ``nodes``/``edges``/
  ``summary``; node ``id`` non-empty and unique; edge ``from``/``kind``/
  ``provenance`` non-empty, ``to`` null or non-empty. It reuses the N2 error
  classes (``GraphMissingError``/``JsonInvalidError``/``SchemaInvalidError``).
- ``render_report`` emits ``GRAPH_REPORT.md``: frontmatter ``generated_by:
  navi`` + ``regenerable: true``, source/schema/kind header, summary counters,
  orphans (no incoming and no outgoing edges, mirroring N3), hubs (top-N by
  degree, tie-broken by id), cycles (SCCs >1 node plus self-loops, bounded),
  and broken edges (``to: null``). Deterministic and idempotent.
- ``render_canvas`` emits a JSON Canvas 1.0 document: vault-graph nodes become
  ``file`` nodes, code-graph nodes become ``text`` nodes; only resolved edges
  are drawn (``to: null`` skipped); deterministic grid layout, deterministic
  edge ids, no timestamps. The output always passes ``validate_canvas``.
- ``validate_canvas`` enforces the JSON Canvas 1.0 spec (top-level arrays,
  required node/edge fields, valid types/colors, unique ids, edge endpoints
  resolve to existing nodes).

Fixtures are copied literally from the real ``graph.json`` (vault) and
``code_graph.json`` (core) node/edge shapes (spec SS6 requirement). The real
graphs have zero broken edges, so the broken-edge path uses a synthetic edge
built from the same literal shape.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.navi_query import (
    GraphMissingError,
    JsonInvalidError,
    SchemaInvalidError,
)
from src.navi_render import (
    CanvasInvalidError,
    load_graph_document,
    main,
    render_canvas,
    render_report,
    validate_canvas,
)

# --- Fixtures copied literally from real graph documents (spec SS6) ------------

#: Literal nodes from /mnt/a/Obsidian/LLM_Workspace/.frankenbrain/graph.json.
REAL_GRAPH_NODES = [
    {
        "id": "00_Frankenbrain/00_INDEX.md",
        "stem": "00_INDEX",
        "tags": [],
        "title": None,
        "type": None,
    },
    {
        "id": "00_Frankenbrain/01_ARQUITECTURA.md",
        "stem": "01_ARQUITECTURA",
        "tags": [],
        "title": None,
        "type": None,
    },
    {
        "id": "00_Frankenbrain/02_BRIDGES.md",
        "stem": "02_BRIDGES",
        "tags": [],
        "title": None,
        "type": None,
    },
    {
        "id": "00_Frankenbrain/06_HARVEST.md",
        "stem": "06_HARVEST",
        "tags": ["harvest", "components", "inventory"],
        "title": "Harvest \u2014 Componentes Externos Adoptados",
        "type": "inventory",
    },
]

#: Literal edges from /mnt/a/Obsidian/LLM_Workspace/.frankenbrain/graph.json.
REAL_GRAPH_EDGES = [
    {
        "from": "00_Frankenbrain/00_INDEX.md",
        "kind": "wikilink",
        "provenance": "EXTRACTED",
        "target": "01_ARQUITECTURA",
        "to": "00_Frankenbrain/01_ARQUITECTURA.md",
    },
    {
        "from": "00_Frankenbrain/00_INDEX.md",
        "kind": "wikilink",
        "provenance": "EXTRACTED",
        "target": "02_BRIDGES",
        "to": "00_Frankenbrain/02_BRIDGES.md",
    },
]

#: Literal nodes from /mnt/a/dev/frankenbrain/.frankenbrain/code_graph.json.
REAL_CODE_NODES = [
    {"id": "src/__init__.py", "kind": "module", "module": "src"},
    {"id": "src/_vault.py", "kind": "module", "module": "src._vault"},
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
        "from": "tests/test_vault_graph.py",
        "kind": "test-covers",
        "provenance": "EXTRACTED",
        "target": "src.vault_graph",
        "to": "src/vault_graph.py",
    },
]

#: A JSON Canvas 1.0 document mirroring the official spec structure (jsoncanvas
#: spec 1.0, 2024-03-11): text/file/link nodes, edges with endpoints.
CANVAS_EXAMPLE = {
    "nodes": [
        {
            "id": "n1",
            "type": "text",
            "x": 0,
            "y": 0,
            "width": 250,
            "height": 60,
            "text": "Hello",
        },
        {
            "id": "n2",
            "type": "file",
            "x": 300,
            "y": 0,
            "width": 250,
            "height": 60,
            "file": "notes/one.md",
        },
        {
            "id": "n3",
            "type": "link",
            "x": 600,
            "y": 0,
            "width": 250,
            "height": 60,
            "url": "https://example.com",
        },
    ],
    "edges": [
        {"id": "e1", "fromNode": "n1", "toNode": "n2", "toEnd": "arrow"},
        {
            "id": "e2",
            "fromNode": "n2",
            "toNode": "n3",
            "fromSide": "right",
            "toSide": "left",
            "color": "4",
        },
    ],
}


def _graph_doc(
    nodes: list[dict],
    edges: list[dict],
    *,
    kind: str | None = None,
    summary: dict | None = None,
) -> dict:
    doc = {
        "schema_version": 1,
        "nodes": nodes,
        "edges": edges,
        "summary": summary
        or {
            "nodes": len(nodes),
            "edges": len(edges),
            "edges_extracted": len(edges),
            "edges_inferred": 0,
        },
    }
    if kind is not None:
        doc["kind"] = kind
    return doc


def _write_graph(tmp_path: Path, doc: dict, name: str = "graph.json") -> Path:
    path = tmp_path / name
    path.write_text(
        json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


#: A vault graph exercising every report section: orphans, hubs, cycles and a
#: broken edge (real graphs have zero broken edges, so one is added here).
REPORT_NODES = REAL_GRAPH_NODES + [
    {
        "id": "00_Frankenbrain/isolated.md",
        "stem": "isolated",
        "tags": [],
        "title": None,
        "type": None,
    },
]

REPORT_EDGES = [
    {
        "from": "00_Frankenbrain/00_INDEX.md",
        "kind": "wikilink",
        "provenance": "EXTRACTED",
        "target": "01_ARQUITECTURA",
        "to": "00_Frankenbrain/01_ARQUITECTURA.md",
    },
    {
        "from": "00_Frankenbrain/00_INDEX.md",
        "kind": "wikilink",
        "provenance": "EXTRACTED",
        "target": "02_BRIDGES",
        "to": "00_Frankenbrain/02_BRIDGES.md",
    },
    {
        "from": "00_Frankenbrain/01_ARQUITECTURA.md",
        "kind": "wikilink",
        "provenance": "EXTRACTED",
        "target": "00_INDEX",
        "to": "00_Frankenbrain/00_INDEX.md",
    },
    {
        "from": "00_Frankenbrain/02_BRIDGES.md",
        "kind": "wikilink",
        "provenance": "EXTRACTED",
        "target": "06_HARVEST",
        "to": "00_Frankenbrain/06_HARVEST.md",
    },
    {
        "from": "00_Frankenbrain/06_HARVEST.md",
        "kind": "wikilink",
        "provenance": "EXTRACTED",
        "target": "02_BRIDGES",
        "to": "00_Frankenbrain/02_BRIDGES.md",
    },
    {
        "from": "00_Frankenbrain/00_INDEX.md",
        "kind": "wikilink",
        "provenance": "EXTRACTED",
        "target": "missing_note",
        "to": None,
    },
]


@pytest.fixture
def report_graph() -> dict:
    return _graph_doc(REPORT_NODES, REPORT_EDGES)


@pytest.fixture
def code_graph() -> dict:
    return _graph_doc(REAL_CODE_NODES, REAL_CODE_EDGES, kind="code_graph")


# --- load_graph_document --------------------------------------------------------


def test_load_accepts_vault_graph(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    doc = load_graph_document(path)
    assert doc["schema_version"] == 1
    assert len(doc["nodes"]) == 4
    assert len(doc["edges"]) == 2


def test_load_accepts_code_graph(tmp_path):
    path = _write_graph(
        tmp_path, _graph_doc(REAL_CODE_NODES, REAL_CODE_EDGES, kind="code_graph")
    )
    doc = load_graph_document(path)
    assert doc["kind"] == "code_graph"
    assert len(doc["nodes"]) == 3


def test_load_missing_graph(tmp_path):
    with pytest.raises(GraphMissingError):
        load_graph_document(tmp_path / "graph.json")


def test_load_invalid_json(tmp_path):
    path = tmp_path / "graph.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(JsonInvalidError):
        load_graph_document(path)


def test_load_missing_nodes(tmp_path):
    path = _write_graph(tmp_path, {"schema_version": 1, "edges": []})
    with pytest.raises(SchemaInvalidError):
        load_graph_document(path)


def test_load_node_without_id(tmp_path):
    doc = _graph_doc([{"stem": "x", "tags": []}], [])
    path = _write_graph(tmp_path, doc)
    with pytest.raises(SchemaInvalidError):
        load_graph_document(path)


def test_load_duplicate_node_id(tmp_path):
    node = {"id": "a.md", "stem": "a", "tags": []}
    path = _write_graph(tmp_path, _graph_doc([node, node], []))
    with pytest.raises(SchemaInvalidError):
        load_graph_document(path)


def test_load_edge_without_from(tmp_path):
    doc = _graph_doc(
        REAL_GRAPH_NODES,
        [{"kind": "wikilink", "provenance": "EXTRACTED", "target": "x", "to": None}],
    )
    path = _write_graph(tmp_path, doc)
    with pytest.raises(SchemaInvalidError):
        load_graph_document(path)


def test_load_edge_bad_to(tmp_path):
    doc = _graph_doc(
        REAL_GRAPH_NODES,
        [
            {
                "from": "a.md",
                "kind": "wikilink",
                "provenance": "EXTRACTED",
                "target": "x",
                "to": 7,
            }
        ],
    )
    path = _write_graph(tmp_path, doc)
    with pytest.raises(SchemaInvalidError):
        load_graph_document(path)


# --- render_report --------------------------------------------------------------


def test_report_frontmatter_markers(report_graph):
    report = render_report(report_graph, source="graph.json")
    assert "generated_by: navi" in report
    assert "regenerable: true" in report


def test_report_header_and_summary(report_graph):
    report = render_report(report_graph, source="graph.json")
    assert "Source: graph.json" in report
    assert "Schema version: 1" in report
    assert "Kind: graph" in report
    assert "- nodes: 5" in report
    assert "- edges: 6" in report
    assert "- edges_extracted: 6" in report
    assert "- edges_inferred: 0" in report


def test_report_kind_from_document(code_graph):
    report = render_report(code_graph, source="code_graph.json")
    assert "Kind: code_graph" in report


def test_report_orphans(report_graph):
    report = render_report(report_graph)
    assert "`00_Frankenbrain/isolated.md`" in report


def test_report_hubs_ranked_by_degree(report_graph):
    report = render_report(report_graph, max_hubs=3)
    index = report.index("## Hubs")
    hubs = report[index:]
    assert "1. `00_Frankenbrain/00_INDEX.md` (4 edges)" in hubs
    assert "2. `00_Frankenbrain/02_BRIDGES.md` (3 edges)" in hubs
    assert "3. `00_Frankenbrain/01_ARQUITECTURA.md` (2 edges)" in hubs


def test_report_cycles(report_graph):
    report = render_report(report_graph)
    assert (
        "`00_Frankenbrain/00_INDEX.md` -> `00_Frankenbrain/01_ARQUITECTURA.md` -> `00_Frankenbrain/00_INDEX.md`"
        in report
    )
    assert (
        "`00_Frankenbrain/02_BRIDGES.md` -> `00_Frankenbrain/06_HARVEST.md` -> `00_Frankenbrain/02_BRIDGES.md`"
        in report
    )


def test_report_self_loop_cycle(tmp_path):
    doc = _graph_doc(
        [{"id": "a.md", "stem": "a", "tags": []}],
        [
            {
                "from": "a.md",
                "kind": "wikilink",
                "provenance": "EXTRACTED",
                "target": "a",
                "to": "a.md",
            }
        ],
    )
    report = render_report(doc)
    assert "`a.md` -> `a.md`" in report


def test_report_broken_edges(report_graph):
    report = render_report(report_graph)
    assert "`00_Frankenbrain/00_INDEX.md` -> `missing_note` (wikilink)" in report


def test_report_empty_sections_say_none(tmp_path):
    doc = _graph_doc([], [])
    report = render_report(doc)
    assert "## Orphans\n\nNone" in report
    assert "## Hubs\n\nNone" in report
    assert "## Cycles\n\nNone" in report
    assert "## Broken edges\n\nNone" in report


def test_report_deterministic(report_graph):
    first = render_report(report_graph, source="graph.json")
    second = render_report(report_graph, source="graph.json")
    assert first == second


def test_report_cycle_budget_truncates(tmp_path):
    nodes = [{"id": f"n{i}.md", "stem": f"n{i}", "tags": []} for i in range(6)]
    edges = [
        {
            "from": f"n{i}.md",
            "kind": "wikilink",
            "provenance": "EXTRACTED",
            "target": f"n{(i + 1) % 3}",
            "to": f"n{(i + 1) % 3}.md",
        }
        for i in range(3)
    ] + [
        {
            "from": f"n{i}.md",
            "kind": "wikilink",
            "provenance": "EXTRACTED",
            "target": f"n{3 + (i + 1) % 3}",
            "to": f"n{3 + (i + 1) % 3}.md",
        }
        for i in range(3, 6)
    ]
    doc = _graph_doc(nodes, edges)
    report = render_report(doc, max_cycles=1)
    assert "more cycles" in report


# --- render_canvas --------------------------------------------------------------


def test_canvas_passes_validation(report_graph):
    canvas = render_canvas(report_graph)
    validate_canvas(canvas)


def test_canvas_vault_nodes_are_files(report_graph):
    canvas = render_canvas(report_graph)
    by_id = {n["id"]: n for n in canvas["nodes"]}
    assert by_id["00_Frankenbrain/00_INDEX.md"]["type"] == "file"
    assert by_id["00_Frankenbrain/00_INDEX.md"]["file"] == "00_Frankenbrain/00_INDEX.md"


def test_canvas_code_nodes_are_text(code_graph):
    canvas = render_canvas(code_graph)
    by_id = {n["id"]: n for n in canvas["nodes"]}
    assert by_id["src/_vault.py"]["type"] == "text"
    assert by_id["src/_vault.py"]["text"] == "src._vault"


def test_canvas_skips_broken_edges(report_graph):
    canvas = render_canvas(report_graph)
    assert len(canvas["edges"]) == 5
    for edge in canvas["edges"]:
        assert edge["toNode"] in {n["id"] for n in canvas["nodes"]}


def test_canvas_edge_ids_deterministic(report_graph):
    first = render_canvas(report_graph)
    second = render_canvas(report_graph)
    assert first == second
    assert [e["id"] for e in first["edges"]] == [
        "edge-0",
        "edge-1",
        "edge-2",
        "edge-3",
        "edge-4",
    ]


def test_canvas_grid_layout_deterministic(report_graph):
    canvas = render_canvas(report_graph)
    xs = [n["x"] for n in canvas["nodes"]]
    ys = [n["y"] for n in canvas["nodes"]]
    assert xs == sorted(xs)
    assert ys == sorted(ys)
    assert all(n["width"] == 240 and n["height"] == 120 for n in canvas["nodes"])


def test_canvas_no_timestamps(report_graph):
    text = json.dumps(render_canvas(report_graph))
    assert "timestamp" not in text


# --- validate_canvas ------------------------------------------------------------


def test_validate_accepts_spec_example():
    validate_canvas(CANVAS_EXAMPLE)


def test_validate_rejects_non_object():
    with pytest.raises(CanvasInvalidError):
        validate_canvas([])


def test_validate_rejects_missing_nodes():
    with pytest.raises(CanvasInvalidError):
        validate_canvas({"edges": []})


def test_validate_rejects_node_without_type():
    with pytest.raises(CanvasInvalidError):
        validate_canvas(
            {
                "nodes": [{"id": "n1", "x": 0, "y": 0, "width": 1, "height": 1}],
                "edges": [],
            }
        )


def test_validate_rejects_bad_node_type():
    with pytest.raises(CanvasInvalidError):
        validate_canvas(
            {
                "nodes": [
                    {
                        "id": "n1",
                        "type": "bogus",
                        "x": 0,
                        "y": 0,
                        "width": 1,
                        "height": 1,
                    }
                ],
                "edges": [],
            }
        )


def test_validate_rejects_text_node_without_text():
    with pytest.raises(CanvasInvalidError):
        validate_canvas(
            {
                "nodes": [
                    {
                        "id": "n1",
                        "type": "text",
                        "x": 0,
                        "y": 0,
                        "width": 1,
                        "height": 1,
                    }
                ],
                "edges": [],
            }
        )


def test_validate_rejects_duplicate_node_id():
    node = {
        "id": "n1",
        "type": "text",
        "x": 0,
        "y": 0,
        "width": 1,
        "height": 1,
        "text": "x",
    }
    with pytest.raises(CanvasInvalidError):
        validate_canvas({"nodes": [node, node], "edges": []})


def test_validate_rejects_edge_to_unknown_node():
    with pytest.raises(CanvasInvalidError):
        validate_canvas(
            {
                "nodes": [
                    {
                        "id": "n1",
                        "type": "text",
                        "x": 0,
                        "y": 0,
                        "width": 1,
                        "height": 1,
                        "text": "x",
                    }
                ],
                "edges": [{"id": "e1", "fromNode": "n1", "toNode": "nope"}],
            }
        )


def test_validate_rejects_bad_color():
    with pytest.raises(CanvasInvalidError):
        validate_canvas(
            {
                "nodes": [
                    {
                        "id": "n1",
                        "type": "text",
                        "x": 0,
                        "y": 0,
                        "width": 1,
                        "height": 1,
                        "text": "x",
                        "color": "9",
                    }
                ],
                "edges": [],
            }
        )


# --- CLI ------------------------------------------------------------------------


def test_cli_report_default_path(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    code = main(["--graph", str(path), "--report", "--no-telemetry"])
    assert code == 0
    out = tmp_path / "GRAPH_REPORT.md"
    assert out.exists()
    assert "generated_by: navi" in out.read_text(encoding="utf-8")


def test_cli_canvas_default_path(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    code = main(["--graph", str(path), "--canvas", "--no-telemetry"])
    assert code == 0
    out = tmp_path / "graph.canvas"
    assert out.exists()
    validate_canvas(json.loads(out.read_text(encoding="utf-8")))


def test_cli_report_out_override(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    out = tmp_path / "custom" / "report.md"
    code = main(["--graph", str(path), "--report", "--out", str(out), "--no-telemetry"])
    assert code == 0
    assert out.exists()


def test_cli_both_flags_render_both(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    code = main(["--graph", str(path), "--report", "--canvas", "--no-telemetry"])
    assert code == 0
    assert (tmp_path / "GRAPH_REPORT.md").exists()
    assert (tmp_path / "graph.canvas").exists()


def test_cli_defaults_to_report(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    code = main(["--graph", str(path), "--no-telemetry"])
    assert code == 0
    assert (tmp_path / "GRAPH_REPORT.md").exists()


def test_cli_ambiguous_out_rejected(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    code = main(
        [
            "--graph",
            str(path),
            "--report",
            "--canvas",
            "--out",
            str(tmp_path / "x"),
            "--no-telemetry",
        ]
    )
    assert code == 2


def test_cli_canonical_out_rejected(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    code = main(
        [
            "--graph",
            str(path),
            "--report",
            "--out",
            str(tmp_path / "00_System" / "x.md"),
            "--no-telemetry",
        ]
    )
    assert code == 2


def test_cli_missing_graph(tmp_path, capsys):
    code = main(["--graph", str(tmp_path / "graph.json"), "--report", "--no-telemetry"])
    assert code == 3
    assert "graph_missing" in capsys.readouterr().err


def test_cli_invalid_json(tmp_path, capsys):
    path = tmp_path / "graph.json"
    path.write_text("{ not json", encoding="utf-8")
    code = main(["--graph", str(path), "--report", "--no-telemetry"])
    assert code == 4
    assert "json_invalid" in capsys.readouterr().err


def test_cli_schema_invalid(tmp_path, capsys):
    path = _write_graph(tmp_path, {"schema_version": 1, "edges": []})
    code = main(["--graph", str(path), "--report", "--no-telemetry"])
    assert code == 5
    assert "schema_invalid" in capsys.readouterr().err


def test_cli_telemetry_events(tmp_path):
    path = _write_graph(tmp_path, _graph_doc(REAL_GRAPH_NODES, REAL_GRAPH_EDGES))
    log = tmp_path / "telemetry.jsonl"
    code = main(["--graph", str(path), "--report", "--telemetry", str(log)])
    assert code == 0
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["event_type"] == "render_started"
    assert json.loads(lines[1])["event_type"] == "render_finished"
