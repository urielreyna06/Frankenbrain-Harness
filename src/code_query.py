"""T24 -- read-only query bridge over the N4 code graph (NaVi-Code-Query).

Second consumer of ``code_graph.json`` (the first is ``navi_render``, N5).
Answers the T26 need -- "que modulos importa X y que tests ejercitan X" -- from
the code graph document alone: it never re-reads the repo, never writes
anything, never infers new edges.

Contract locked by ``tests/test_code_query.py``:

- ``load_code_graph`` validates the code-graph contract (``kind:
  "code_graph"``; node ``id``/``module`` non-empty and unique, node ``kind`` in
  ``module``/``test``/``function``/``method``; edge
  ``from``/``to``/``target``/``kind``/``provenance`` non-empty, edge ``kind``
  in ``import``/``test-covers``/``defines``/``calls``). Reuses the N2 error
  classes.
- Node identifiers resolve by exact relpath id or by dotted module name.
- ``imports`` = outgoing ``import`` edges; ``imported_by`` = incoming
  ``import`` edges; ``tests`` = incoming ``test-covers`` edges; ``covers`` =
  outgoing ``test-covers`` edges; ``explain`` = node + all four neighborhoods.
- Query output is deterministic and contains no timestamps.

Spec: vault ``10_Specs/spec-knowledge-graph.md`` (N4 row); backlog T24.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

try:
    from src.code_graph import SCHEMA_VERSION
    from src.navi_query import (
        GraphMissingError,
        GraphQueryError,
        InvalidQueryError,
        JsonInvalidError,
        NodeNotFoundError,
        SchemaInvalidError,
        TelemetryError,
    )
    from src.telemetry import emit_event
except ImportError:  # pragma: no cover - direct-invocation fallback
    from code_graph import SCHEMA_VERSION  # type: ignore[no-redef]
    from navi_query import (  # type: ignore[no-redef]
        GraphMissingError,
        GraphQueryError,
        InvalidQueryError,
        JsonInvalidError,
        NodeNotFoundError,
        SchemaInvalidError,
        TelemetryError,
    )
    from telemetry import emit_event  # type: ignore[no-redef]

#: Default graph path mirrors N4's derived-artifact location (repo root).
DEFAULT_GRAPH = Path.cwd() / ".frankenbrain" / "code_graph.json"

_VALID_NODE_KINDS = ("module", "test", "function", "method")
_VALID_EDGE_KINDS = ("import", "test-covers", "defines", "calls")
#: Module-name lookups only consider file-level nodes: function and method
#: nodes (D112) share their module's ``module`` value.
_FILE_NODE_KINDS = ("module", "test")


def validate_schema(data: dict) -> None:
    """Raise SchemaInvalidError unless *data* matches the N4 code-graph contract."""
    if not isinstance(data, dict):
        raise SchemaInvalidError("code graph document is not a JSON object")
    if data.get("kind") != "code_graph":
        raise SchemaInvalidError(
            f"expected kind 'code_graph', got {data.get('kind')!r}"
        )
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SchemaInvalidError(
            f"unsupported schema_version {data.get('schema_version')!r}; "
            f"expected {SCHEMA_VERSION}"
        )
    for key in ("nodes", "edges", "summary"):
        expected = list if key != "summary" else dict
        if not isinstance(data.get(key), expected):
            raise SchemaInvalidError(
                f"code graph {key!r} must be a {expected.__name__}, got "
                f"{type(data.get(key)).__name__}"
            )
    seen_ids: set[str] = set()
    for node in data["nodes"]:
        if not isinstance(node, dict):
            raise SchemaInvalidError("every node must be an object")
        for key in ("id", "module"):
            if not isinstance(node.get(key), str) or not node[key]:
                raise SchemaInvalidError(f"node {key!r} must be a non-empty string")
        if node["id"] in seen_ids:
            raise SchemaInvalidError(f"duplicate node id: {node['id']}")
        seen_ids.add(node["id"])
        if node.get("kind") not in _VALID_NODE_KINDS:
            raise SchemaInvalidError(
                f"node kind must be one of {_VALID_NODE_KINDS}, got {node.get('kind')!r}"
            )
    for edge in data["edges"]:
        if not isinstance(edge, dict):
            raise SchemaInvalidError("every edge must be an object")
        for key in ("from", "to", "target", "kind", "provenance"):
            if not isinstance(edge.get(key), str) or not edge[key]:
                raise SchemaInvalidError(f"edge {key!r} must be a non-empty string")
        if edge.get("kind") not in _VALID_EDGE_KINDS:
            raise SchemaInvalidError(
                f"edge kind must be one of {_VALID_EDGE_KINDS}, got {edge.get('kind')!r}"
            )


def load_code_graph(path: str | Path) -> dict:
    """Read and validate a code_graph.json. Read-only.

    Raises:
        GraphMissingError: the file does not exist or cannot be read.
        JsonInvalidError: the file is not valid JSON.
        SchemaInvalidError: the document is not an N4 code graph.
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
    validate_schema(data)
    return data


def _resolve_node(graph: dict, node: str) -> str:
    """Return the canonical node id for a query identifier.

    Matches the exact relpath id first, then the dotted module name. A module
    name is unique in the code graph (each module maps to one file), so no
    ambiguity is possible.
    """
    if not isinstance(node, str) or not node.strip():
        raise InvalidQueryError("empty node identifier")
    query = node.strip()
    if query in {n["id"] for n in graph["nodes"]}:
        return query
    matches = [
        n["id"]
        for n in graph["nodes"]
        if n["module"] == query and n.get("kind") in _FILE_NODE_KINDS
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise NodeNotFoundError(
            f"node identifier {query!r} is ambiguous; candidates: " + ", ".join(matches)
        )
    raise NodeNotFoundError(f"node not found: {query}")


def _edges(graph: dict, node_id: str, kind: str, direction: str) -> list[dict]:
    """Edges of one *kind* touching *node_id*, deterministically sorted."""
    items = [
        edge
        for edge in graph["edges"]
        if edge["kind"] == kind
        and (
            edge["from"] == node_id
            if direction == "outgoing"
            else edge["to"] == node_id
        )
    ]
    items.sort(key=lambda edge: (edge["from"], edge["to"], edge["target"]))
    return items


def imports(graph: dict, node: str) -> list[dict]:
    """Modules *node* imports (outgoing ``import`` edges).

    Raises:
        NodeNotFoundError: the node does not exist.
        InvalidQueryError: the identifier is empty.
    """
    return _edges(graph, _resolve_node(graph, node), "import", "outgoing")


def imported_by(graph: dict, node: str) -> list[dict]:
    """Modules that import *node* (incoming ``import`` edges)."""
    return _edges(graph, _resolve_node(graph, node), "import", "incoming")


def covering_tests(graph: dict, node: str) -> list[dict]:
    """Tests that exercise *node* (incoming ``test-covers`` edges)."""
    return _edges(graph, _resolve_node(graph, node), "test-covers", "incoming")


def covers(graph: dict, node: str) -> list[dict]:
    """Modules covered by test *node* (outgoing ``test-covers`` edges)."""
    return _edges(graph, _resolve_node(graph, node), "test-covers", "outgoing")


def explain(graph: dict, node: str) -> dict:
    """Full neighborhood of *node*: the node plus all four edge groups."""
    node_id = _resolve_node(graph, node)
    node_doc = next(n for n in graph["nodes"] if n["id"] == node_id)
    imports_edges = _edges(graph, node_id, "import", "outgoing")
    imported_by_edges = _edges(graph, node_id, "import", "incoming")
    tests_edges = _edges(graph, node_id, "test-covers", "incoming")
    covers_edges = _edges(graph, node_id, "test-covers", "outgoing")
    return {
        "node": node_doc,
        "imports": imports_edges,
        "imported_by": imported_by_edges,
        "tests": tests_edges,
        "covers": covers_edges,
        "summary": {
            "imports": len(imports_edges),
            "imported_by": len(imported_by_edges),
            "tests": len(tests_edges),
            "covers": len(covers_edges),
        },
    }


# --- CLI ------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Query a code_graph.json deterministically (T24). Read-only."
    )
    parser.add_argument(
        "--graph",
        type=Path,
        default=DEFAULT_GRAPH,
        help=f"Path to code_graph.json (default: {DEFAULT_GRAPH}).",
    )
    parser.add_argument(
        "--telemetry",
        type=Path,
        default=None,
        help="JSONL for code_query events (default: disabled).",
    )
    parser.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Disable telemetry entirely.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_imports = subparsers.add_parser("imports", help="Modules a node imports.")
    p_imports.add_argument("node", help="Node relpath id or dotted module name.")

    p_imported_by = subparsers.add_parser(
        "imported-by", help="Modules that import a node."
    )
    p_imported_by.add_argument("node", help="Node relpath id or dotted module name.")

    p_tests = subparsers.add_parser("tests", help="Tests that exercise a node.")
    p_tests.add_argument("node", help="Node relpath id or dotted module name.")

    p_covers = subparsers.add_parser("covers", help="Modules covered by a test node.")
    p_covers.add_argument("node", help="Node relpath id or dotted module name.")

    p_explain = subparsers.add_parser("explain", help="Full neighborhood of a node.")
    p_explain.add_argument("node", help="Node relpath id or dotted module name.")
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
            agent="code-query",
            model="n/a",
        )
    except OSError as exc:
        raise TelemetryError(
            f"cannot write telemetry at {telemetry_path}: {exc}"
        ) from exc


def _query_key(args: argparse.Namespace) -> str:
    """A stable, hashable key for the query (no node content included)."""
    return f"{args.command}:{args.node}"


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    telemetry_path: Path | None = None
    if not args.no_telemetry:
        telemetry_path = args.telemetry

    query_key = _query_key(args)
    started = time.perf_counter()

    try:
        if telemetry_path is not None:
            _emit(
                telemetry_path,
                "code_query_started",
                payload={"query_type": args.command, "node": args.node},
            )
        graph = load_code_graph(args.graph)
        if args.command == "imports":
            result = imports(graph, args.node)
        elif args.command == "imported-by":
            result = imported_by(graph, args.node)
        elif args.command == "tests":
            result = covering_tests(graph, args.node)
        elif args.command == "covers":
            result = covers(graph, args.node)
        else:  # explain
            result = explain(graph, args.node)
        payload = {
            "query_type": args.command,
            "node": args.node,
            "result_count": (
                len(result) if isinstance(result, list) else len(result["summary"])
            ),
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }
        if telemetry_path is not None:
            _emit(telemetry_path, "code_query_finished", payload=payload)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
        return 0
    except GraphQueryError as exc:
        if telemetry_path is not None:
            try:
                _emit(
                    telemetry_path,
                    "code_query_failed",
                    payload={
                        "query_type": args.command,
                        "node": args.node,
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
