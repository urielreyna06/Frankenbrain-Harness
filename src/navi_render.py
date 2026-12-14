"""N5 -- deterministic graph report + JSON Canvas export (NaVi-Render).

Reads a graph document -- either the N1 vault graph (``graph.json``) or the
N4 code graph (``code_graph.json``) -- and renders two derived artifacts:

- ``GRAPH_REPORT.md``: a human-readable summary (source/schema/kind header,
  summary counters, orphans, hubs, cycles, broken edges). Carries frontmatter
  ``generated_by: navi`` + ``regenerable: true``.
- ``<graph>.canvas``: a JSON Canvas 1.0 export for Obsidian. Vault-graph nodes
  become ``file`` nodes; code-graph nodes become ``text`` nodes (their files
  are not in the vault, so file links would be broken). Only resolved edges
  are drawn; ``to: null`` edges are skipped.

Both outputs are byte-deterministic (sorted, no timestamps) and idempotent.
They are derived artifacts: the CLI writes them next to the input graph
(``.frankenbrain/`` by default), never into canonical memory. The spec SS5
vault-note path (single writer + ``expect_head``) is out of scope for T27.

Contract locked by ``tests/test_navi_render.py``:

- ``load_graph_document`` accepts both N1 and N4 documents (lenient: node
  ``id`` non-empty/unique; edge ``from``/``kind``/``provenance`` non-empty,
  ``to`` null or non-empty). Reuses the N2 error classes.
- ``render_report`` / ``render_canvas`` are pure against the graph document.
- ``validate_canvas`` enforces the JSON Canvas 1.0 spec (jsoncanvas.org,
  version 1.0, 2024-03-11).

Spec: vault ``10_Specs/spec-knowledge-graph.md`` (SS4.4, N5 row).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

try:
    from src._vault import atomic_write_text
    from src.navi_query import (
        DEFAULT_GRAPH,
        DEFAULT_TELEMETRY,
        GraphMissingError,
        GraphQueryError,
        JsonInvalidError,
        SchemaInvalidError,
        TelemetryError,
    )
    from src.telemetry import emit_event
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import atomic_write_text  # type: ignore[no-redef]
    from navi_query import (  # type: ignore[no-redef]
        DEFAULT_GRAPH,
        DEFAULT_TELEMETRY,
        GraphMissingError,
        GraphQueryError,
        JsonInvalidError,
        SchemaInvalidError,
        TelemetryError,
    )
    from telemetry import emit_event  # type: ignore[no-redef]

#: Canonical taxonomy folders: never a valid ``--out`` destination.
_CANONICAL_FOLDERS = ("00_System", "10_Specs", "20_Checkpoints", "30_Skills")

#: Protected names: never a valid ``--out`` destination, in any location.
_PROTECTED_NAMES = ("graph.json", "session-pack.md", "decision-log.md")

#: JSON Canvas 1.0 preset colors (spec Color section).
_PRESET_COLORS = {"1", "2", "3", "4", "5", "6"}
_VALID_TYPES = ("text", "file", "link", "group")
_VALID_SIDES = ("top", "right", "bottom", "left")
_VALID_ENDS = ("none", "arrow")

#: Deterministic edge color by graph edge kind (preset colors).
_EDGE_COLORS = {
    "import": "4",
    "test-covers": "5",
    "wikilink": "1",
}

#: Deterministic node color by node type (vault graph) or kind (code graph).
_NODE_COLORS = {
    "module": "4",
    "test": "5",
    "agent": "1",
    "checkpoint": "2",
    "context": "3",
    "impl": "4",
    "inventory": "5",
    "pack": "6",
    "skill": "2",
    "spec": "3",
    "study-guide": "5",
    "system": "6",
}


class CanvasInvalidError(GraphQueryError):
    """The canvas document does not match the JSON Canvas 1.0 spec."""

    code = "canvas_invalid"
    exit_code = 6


# --- Loading --------------------------------------------------------------------


def _validate_document(data: dict) -> None:
    """Raise SchemaInvalidError unless *data* is an N1/N4 graph document."""
    if not isinstance(data, dict):
        raise SchemaInvalidError("graph document is not a JSON object")
    for key in ("nodes", "edges", "summary"):
        expected = list if key != "summary" else dict
        if not isinstance(data.get(key), expected):
            raise SchemaInvalidError(
                f"graph {key!r} must be a {expected.__name__}, got "
                f"{type(data.get(key)).__name__}"
            )
    seen_ids: set[str] = set()
    for node in data["nodes"]:
        if not isinstance(node, dict):
            raise SchemaInvalidError("every node must be an object")
        if not isinstance(node.get("id"), str) or not node["id"]:
            raise SchemaInvalidError("node 'id' must be a non-empty string")
        if node["id"] in seen_ids:
            raise SchemaInvalidError(f"duplicate node id: {node['id']}")
        seen_ids.add(node["id"])
    for edge in data["edges"]:
        if not isinstance(edge, dict):
            raise SchemaInvalidError("every edge must be an object")
        for key in ("from", "kind", "provenance"):
            if not isinstance(edge.get(key), str) or not edge[key]:
                raise SchemaInvalidError(f"edge {key!r} must be a non-empty string")
        if edge.get("to") is not None and not isinstance(edge["to"], str):
            raise SchemaInvalidError("edge 'to' must be a string or null")


def load_graph_document(path: str | Path) -> dict:
    """Read and validate a graph document (N1 vault graph or N4 code graph).

    Lenient by design: unlike ``navi_query.validate_schema`` it does not
    require ``stem`` on nodes, so ``code_graph.json`` nodes (``module``/``kind``)
    load too.

    Raises:
        GraphMissingError: the file does not exist or cannot be read.
        JsonInvalidError: the file is not valid JSON.
        SchemaInvalidError: the document is not an N1/N4 graph.
    """
    graph_path = Path(path)
    try:
        text = graph_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise GraphMissingError(f"graph file does not exist: {graph_path}") from exc
    except OSError as exc:
        raise GraphMissingError(f"cannot read graph {graph_path}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise JsonInvalidError(f"invalid JSON in {graph_path}: {exc}") from exc
    _validate_document(data)
    return data


# --- Report ---------------------------------------------------------------------


def _orphans(graph: dict) -> list[str]:
    """Sorted node ids with neither incoming nor outgoing edges.

    Mirrors N3's definition: any edge contributes its ``from`` to outgoing; a
    resolved edge contributes its ``to`` to incoming.
    """
    outgoing = {edge["from"] for edge in graph["edges"]}
    incoming = {edge["to"] for edge in graph["edges"] if edge["to"] is not None}
    return sorted(
        node["id"]
        for node in graph["nodes"]
        if node["id"] not in outgoing and node["id"] not in incoming
    )


def _hubs(graph: dict, max_hubs: int) -> list[tuple[str, int]]:
    """Top-*max_hubs* nodes by degree (incoming + outgoing), tie-broken by id."""
    incoming: dict[str, int] = {}
    outgoing: dict[str, int] = {}
    for edge in graph["edges"]:
        outgoing[edge["from"]] = outgoing.get(edge["from"], 0) + 1
        if edge["to"] is not None:
            incoming[edge["to"]] = incoming.get(edge["to"], 0) + 1
    degrees = {
        node["id"]: incoming.get(node["id"], 0) + outgoing.get(node["id"], 0)
        for node in graph["nodes"]
    }
    ranked = sorted(degrees.items(), key=lambda kv: (-kv[1], kv[0]))
    return ranked[:max_hubs]


def _sccs(adj: dict[str, list[str]]) -> list[list[str]]:
    """Strongly connected components (Kosaraju) over resolved edges.

    Deterministic: adjacency lists are sorted; components are sorted.
    """
    nodes = sorted(adj)
    visited: set[str] = set()
    order: list[str] = []
    for start in nodes:
        if start in visited:
            continue
        stack: list[tuple[str, object]] = [(start, iter(sorted(adj[start])))]
        visited.add(start)
        while stack:
            node, it = stack[-1]
            advanced = False
            for nxt in it:
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append((nxt, iter(sorted(adj.get(nxt, [])))))
                    advanced = True
                    break
            if not advanced:
                stack.pop()
                order.append(node)
    radj: dict[str, list[str]] = {}
    for source in adj:
        for target in adj[source]:
            radj.setdefault(target, []).append(source)
    for targets in radj.values():
        targets.sort()
    visited = set()
    components: list[list[str]] = []
    for start in reversed(order):
        if start in visited:
            continue
        component: list[str] = []
        stack = [start]
        visited.add(start)
        while stack:
            node = stack.pop()
            component.append(node)
            for nxt in reversed(radj.get(node, [])):
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append(nxt)
        components.append(sorted(component))
    return components


def _cycles(graph: dict) -> list[str]:
    """Cycle descriptions: SCCs >1 node as chains, plus self-loops.

    Deterministic: cycles sorted by their smallest node id. A self-loop inside
    a multi-node SCC is subsumed by the chain. Returns the full list; the
    caller applies the display budget.
    """
    resolved = [edge for edge in graph["edges"] if edge["to"] is not None]
    adj: dict[str, set[str]] = {}
    for edge in resolved:
        adj.setdefault(edge["from"], set()).add(edge["to"])
    adj = {k: sorted(v) for k, v in adj.items()}
    components = _sccs(adj)
    single = {component[0] for component in components if len(component) == 1}
    cycles: list[tuple[str, str]] = []
    for component in components:
        if len(component) > 1:
            chain = " -> ".join(f"`{node}`" for node in component)
            cycles.append((component[0], f"{chain} -> `{component[0]}`"))
    for edge in resolved:
        if edge["from"] == edge["to"] and edge["from"] in single:
            cycles.append((edge["from"], f"`{edge['from']}` -> `{edge['from']}`"))
    cycles.sort(key=lambda item: item[0])
    return [description for _, description in cycles]


def _broken_edges(graph: dict) -> list[dict]:
    """Edges with ``to: null``, sorted by (from, target, kind)."""
    return sorted(
        (edge for edge in graph["edges"] if edge["to"] is None),
        key=lambda edge: (edge["from"], edge["target"], edge["kind"]),
    )


def render_report(
    graph: dict,
    *,
    source: str | None = None,
    max_hubs: int = 10,
    max_cycles: int = 20,
) -> str:
    """Render ``GRAPH_REPORT.md`` from a graph document. Pure and deterministic."""
    summary = graph["summary"]
    lines = [
        "---",
        "generated_by: navi",
        "regenerable: true",
        "---",
        "",
        "# Graph Report",
        "",
        f"- Source: {source or 'unknown'}",
        f"- Schema version: {graph['schema_version']}",
        f"- Kind: {graph.get('kind', 'graph')}",
        "",
        "## Summary",
        "",
        f"- nodes: {summary['nodes']}",
        f"- edges: {summary['edges']}",
        f"- edges_extracted: {summary['edges_extracted']}",
        f"- edges_inferred: {summary['edges_inferred']}",
        "",
        "## Orphans",
        "",
    ]
    orphans = _orphans(graph)
    if orphans:
        lines.extend(f"- `{node}`" for node in orphans)
    else:
        lines.append("None")
    lines.extend(["", "## Hubs", ""])
    hubs = _hubs(graph, max_hubs)
    if hubs:
        for rank, (node, degree) in enumerate(hubs, start=1):
            lines.append(f"{rank}. `{node}` ({degree} edges)")
    else:
        lines.append("None")
    lines.extend(["", "## Cycles", ""])
    cycles = _cycles(graph)
    if cycles:
        lines.extend(f"- {cycle}" for cycle in cycles[:max_cycles])
        if len(cycles) > max_cycles:
            lines.append("")
            lines.append(
                f"\u2026 and {len(cycles) - max_cycles} more cycles "
                f"(showing first {max_cycles})"
            )
    else:
        lines.append("None")
    lines.extend(["", "## Broken edges", ""])
    broken = _broken_edges(graph)
    if broken:
        lines.extend(
            f"- `{edge['from']}` -> `{edge['target']}` ({edge['kind']})"
            for edge in broken
        )
    else:
        lines.append("None")
    return "\n".join(lines) + "\n"


# --- Canvas ---------------------------------------------------------------------


def _valid_color(color: object) -> bool:
    """True for a JSON Canvas color: a preset ("1".."6") or ``#RRGGBB`` hex."""
    if not isinstance(color, str):
        return False
    if color in _PRESET_COLORS:
        return True
    if len(color) == 7 and color.startswith("#"):
        try:
            int(color[1:], 16)
            return True
        except ValueError:
            return False
    return False


def validate_canvas(canvas: object) -> None:
    """Raise CanvasInvalidError unless *canvas* matches JSON Canvas 1.0."""
    if not isinstance(canvas, dict):
        raise CanvasInvalidError("canvas is not a JSON object")
    for key in ("nodes", "edges"):
        if not isinstance(canvas.get(key), list):
            raise CanvasInvalidError(f"canvas {key!r} must be an array")
    node_ids: set[str] = set()
    for node in canvas["nodes"]:
        if not isinstance(node, dict):
            raise CanvasInvalidError("every node must be an object")
        for key in ("id", "type"):
            if not isinstance(node.get(key), str) or not node[key]:
                raise CanvasInvalidError(f"node {key!r} must be a non-empty string")
        if node["type"] not in _VALID_TYPES:
            raise CanvasInvalidError(f"invalid node type: {node['type']}")
        for key in ("x", "y", "width", "height"):
            if not isinstance(node.get(key), int):
                raise CanvasInvalidError(f"node {key!r} must be an integer")
        if node["id"] in node_ids:
            raise CanvasInvalidError(f"duplicate node id: {node['id']}")
        node_ids.add(node["id"])
        required = {"text": "text", "file": "file", "link": "url"}.get(node["type"])
        if required is not None and (
            not isinstance(node.get(required), str) or not node[required]
        ):
            raise CanvasInvalidError(
                f"{node['type']} node must have a non-empty {required!r}"
            )
        if node.get("color") is not None and not _valid_color(node["color"]):
            raise CanvasInvalidError(f"invalid color: {node['color']}")
    edge_ids: set[str] = set()
    for edge in canvas["edges"]:
        if not isinstance(edge, dict):
            raise CanvasInvalidError("every edge must be an object")
        for key in ("id", "fromNode", "toNode"):
            if not isinstance(edge.get(key), str) or not edge[key]:
                raise CanvasInvalidError(f"edge {key!r} must be a non-empty string")
        if edge["id"] in edge_ids:
            raise CanvasInvalidError(f"duplicate edge id: {edge['id']}")
        edge_ids.add(edge["id"])
        if edge["fromNode"] not in node_ids or edge["toNode"] not in node_ids:
            raise CanvasInvalidError("edge references an unknown node")
        for key in ("fromSide", "toSide"):
            if edge.get(key) is not None and edge[key] not in _VALID_SIDES:
                raise CanvasInvalidError(f"invalid {key}: {edge[key]}")
        for key in ("fromEnd", "toEnd"):
            if edge.get(key) is not None and edge[key] not in _VALID_ENDS:
                raise CanvasInvalidError(f"invalid {key}: {edge[key]}")
        if edge.get("color") is not None and not _valid_color(edge["color"]):
            raise CanvasInvalidError(f"invalid color: {edge['color']}")


def _node_color(node: dict, is_code: bool) -> str:
    key = node.get("kind" if is_code else "type")
    return _NODE_COLORS.get(key, "1")


def render_canvas(
    graph: dict,
    *,
    cols: int = 8,
    cell_w: int = 260,
    cell_h: int = 160,
    node_w: int = 240,
    node_h: int = 120,
) -> dict:
    """Render a JSON Canvas 1.0 document from a graph document.

    Vault-graph nodes become ``file`` nodes; code-graph nodes become ``text``
    nodes (their files are not in the vault). Only resolved edges are drawn.
    Deterministic: sorted nodes/edges, grid layout, no timestamps.
    """
    is_code = any("module" in node for node in graph["nodes"])
    canvas_nodes: list[dict] = []
    for index, node in enumerate(sorted(graph["nodes"], key=lambda n: n["id"])):
        canvas_node: dict = {
            "id": node["id"],
            "type": "text" if is_code else "file",
            "x": (index % cols) * cell_w,
            "y": (index // cols) * cell_h,
            "width": node_w,
            "height": node_h,
        }
        if is_code:
            canvas_node["text"] = node["module"]
        else:
            canvas_node["file"] = node["id"]
        canvas_node["color"] = _node_color(node, is_code)
        canvas_nodes.append(canvas_node)
    resolved = sorted(
        (edge for edge in graph["edges"] if edge["to"] is not None),
        key=lambda edge: (edge["from"], edge["to"], edge["kind"]),
    )
    canvas_edges = [
        {
            "id": f"edge-{index}",
            "fromNode": edge["from"],
            "toNode": edge["to"],
            "toEnd": "arrow",
            "color": _EDGE_COLORS.get(edge["kind"], "1"),
        }
        for index, edge in enumerate(resolved)
    ]
    return {"nodes": canvas_nodes, "edges": canvas_edges}


# --- CLI ------------------------------------------------------------------------


def _reject_out(path: Path) -> bool:
    """True when *path* may not be written to (canonical memory or a protected
    name). Mirrors N3's guard."""
    if path.name in _PROTECTED_NAMES:
        return True
    if any(part in _CANONICAL_FOLDERS for part in path.parts):
        return True
    return False


def _write_output(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, text)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Render a graph document as a report and/or JSON Canvas (N5)."
    )
    parser.add_argument(
        "--graph",
        type=Path,
        default=DEFAULT_GRAPH,
        help=f"Path to a graph document (default: {DEFAULT_GRAPH}).",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="Render GRAPH_REPORT.md (default when neither flag is given).",
    )
    parser.add_argument(
        "--canvas",
        action="store_true",
        help="Render a JSON Canvas export.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Override the default output path (requires exactly one of "
        "--report/--canvas).",
    )
    parser.add_argument(
        "--telemetry",
        type=Path,
        default=None,
        help=f"JSONL for render events (default: {DEFAULT_TELEMETRY}).",
    )
    parser.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Disable telemetry entirely.",
    )
    return parser


def _emit(
    telemetry_path: Path,
    event_type: str,
    *,
    payload: dict,
    result_status: str = "success",
) -> None:
    """Emit one canonical telemetry event; failures surface as TelemetryError."""
    try:
        emit_event(
            telemetry_path,
            event_type,
            payload=payload,
            result_status=result_status,
            runtime="local-cli",
            agent="navi-render",
            model="n/a",
        )
    except OSError as exc:
        raise TelemetryError(
            f"cannot write telemetry at {telemetry_path}: {exc}"
        ) from exc


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    do_report = args.report
    do_canvas = args.canvas
    if not do_report and not do_canvas:
        do_report = True

    if args.out is not None and do_report and do_canvas:
        print(
            "Error: --out requires exactly one of --report/--canvas",
            file=sys.stderr,
        )
        return 2
    if args.out is not None and _reject_out(args.out):
        print(f"Error: invalid --out path: {args.out}", file=sys.stderr)
        return 2

    telemetry_path: Path | None = None
    if not args.no_telemetry:
        telemetry_path = args.telemetry or DEFAULT_TELEMETRY

    started = time.perf_counter()
    try:
        if telemetry_path is not None:
            _emit(
                telemetry_path,
                "render_started",
                payload={
                    "graph": str(args.graph),
                    "report": do_report,
                    "canvas": do_canvas,
                },
            )
        graph = load_graph_document(args.graph)
        outputs: list[str] = []
        if do_report:
            out = (
                args.out
                if args.out is not None
                else args.graph.parent / "GRAPH_REPORT.md"
            )
            _write_output(out, render_report(graph, source=str(args.graph)))
            outputs.append(str(out))
        if do_canvas:
            out = (
                args.out
                if args.out is not None
                else args.graph.parent / f"{args.graph.stem}.canvas"
            )
            canvas = render_canvas(graph)
            validate_canvas(canvas)
            _write_output(out, json.dumps(canvas, indent=2, ensure_ascii=False) + "\n")
            outputs.append(str(out))
        if telemetry_path is not None:
            _emit(
                telemetry_path,
                "render_finished",
                payload={
                    "outputs": outputs,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                },
            )
        for out in outputs:
            print(f"Wrote {out}")
        return 0
    except GraphQueryError as exc:
        if telemetry_path is not None:
            try:
                _emit(
                    telemetry_path,
                    "render_failed",
                    payload={
                        "error": exc.code,
                        "reason": exc.message,
                        "duration_ms": int((time.perf_counter() - started) * 1000),
                    },
                    result_status="failed",
                )
            except GraphQueryError:
                pass
        print(f"Error ({exc.code}): {exc.message}", file=sys.stderr)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
