"""N2 -- deterministic graph query bridge (NaVi-Query).

Read-only reader over a ``graph.json`` produced by ``vault_graph`` (N1).
Answers ``neighbors`` / ``path`` / ``explain`` from the graph document alone:
it never re-reads the vault, never writes anything, never infers new edges.

Contract locked by ``tests/test_navi_query.py``:

- Edge ``resolution`` is ``resolved`` (``to`` set), ``unresolved`` (``to`` null
  and <2 node stems match), or ``ambiguous`` (``to`` null and >=2 node stems
  match); ambiguous edges carry their ``candidates``.
- ``path`` traverses resolved edges only, is bounded by depth/nodes, returns
  *all* shortest paths (the spec defines no tie-break, so no arbitrary pick),
  and reports ``found: false`` explicitly.
- Every relation preserves ``provenance: EXTRACTED``; nothing is ``INFERRED``.
- Query output is deterministic and contains no timestamps.

Spec: vault ``10_Specs/spec-knowledge-graph.md`` (SS4.2, N2 row).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import deque
from pathlib import Path

try:
    from src._vault import DEFAULT_VAULT
    from src.telemetry import content_sha256, emit_event
    from src.vault_graph import SCHEMA_VERSION
    from src.workspace import resolve_default_telemetry_path
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import DEFAULT_VAULT  # type: ignore[no-redef]
    from telemetry import content_sha256, emit_event  # type: ignore[no-redef]
    from vault_graph import SCHEMA_VERSION  # type: ignore[no-redef]

#: Default graph path mirrors N1's derived-artifact location.
DEFAULT_GRAPH = DEFAULT_VAULT / ".frankenbrain" / "graph.json"
#: Single configured telemetry destination (M06/TD14): the workspace
#: descriptor's ``defaults.telemetry.path`` resolved against the vault, falling
#: back to the historical ``<vault>/.frankenbrain/telemetry.jsonl``.
DEFAULT_TELEMETRY, _ = resolve_default_telemetry_path()

MAX_DEPTH = 20
MAX_NODES = 1000

#: Exit code when ``--vault`` is given and the freshness gate rejects a *stale*
#: graph.json before any query runs (T09/M05). Mirrors ``navi_drift``'s
#: ``GRAPH_STALE_EXIT_CODE``: missing/corrupt graphs keep surfacing as 3/4/5
#: via ``load_graph``; this code is reserved for the one state that previously
#: had no rejection at all -- a graph that parses but no longer matches the
#: vault it claims to describe.
GRAPH_STALE_EXIT_CODE = 10


class GraphQueryError(Exception):
    """Base for every N2 failure. Carries a machine code and CLI exit code."""

    code = "query_error"
    exit_code = 1

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class GraphMissingError(GraphQueryError):
    code = "graph_missing"
    exit_code = 3


class JsonInvalidError(GraphQueryError):
    code = "json_invalid"
    exit_code = 4


class SchemaInvalidError(GraphQueryError):
    code = "schema_invalid"
    exit_code = 5


class NodeNotFoundError(GraphQueryError):
    code = "node_not_found"
    exit_code = 6


class InvalidQueryError(GraphQueryError):
    code = "invalid_query"
    exit_code = 7


class LimitExceededError(GraphQueryError):
    code = "limit_exceeded"
    exit_code = 8


class TelemetryError(GraphQueryError):
    code = "telemetry_failed"
    exit_code = 9


def _require_schema_shape(data: dict, key: str, kind: type) -> None:
    if not isinstance(data.get(key), kind):
        raise SchemaInvalidError(
            f"graph {key!r} must be a {kind.__name__}, got "
            f"{type(data.get(key)).__name__}"
        )


def validate_schema(data: dict) -> None:
    """Raise SchemaInvalidError unless *data* matches the N1 graph contract."""
    if not isinstance(data, dict):
        raise SchemaInvalidError("graph document is not a JSON object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SchemaInvalidError(
            f"unsupported schema_version {data.get('schema_version')!r}; "
            f"expected {SCHEMA_VERSION}"
        )
    _require_schema_shape(data, "nodes", list)
    _require_schema_shape(data, "edges", list)
    _require_schema_shape(data, "summary", dict)

    seen_ids: set[str] = set()
    for node in data["nodes"]:
        if not isinstance(node, dict):
            raise SchemaInvalidError("every node must be an object")
        for key in ("id", "stem"):
            if not isinstance(node.get(key), str) or not node[key]:
                raise SchemaInvalidError(f"node {key!r} must be a non-empty string")
        if node["id"] in seen_ids:
            raise SchemaInvalidError(f"duplicate node id: {node['id']}")
        seen_ids.add(node["id"])
        if node.get("title") is not None and not isinstance(node["title"], str):
            raise SchemaInvalidError("node title must be a string or null")
        if node.get("type") is not None and not isinstance(node["type"], str):
            raise SchemaInvalidError("node type must be a string or null")
        if not isinstance(node.get("tags"), list) or not all(
            isinstance(t, str) for t in node["tags"]
        ):
            raise SchemaInvalidError("node tags must be a list of strings")

    for edge in data["edges"]:
        if not isinstance(edge, dict):
            raise SchemaInvalidError("every edge must be an object")
        for key in ("from", "target", "kind", "provenance"):
            if not isinstance(edge.get(key), str) or not edge[key]:
                raise SchemaInvalidError(f"edge {key!r} must be a non-empty string")
        if edge.get("to") is not None and not isinstance(edge["to"], str):
            raise SchemaInvalidError("edge 'to' must be a string or null")


def load_graph(path: str | Path) -> dict:
    """Read and validate a graph.json. Read-only.

    Raises:
        GraphMissingError: the file does not exist or cannot be read.
        JsonInvalidError: the file is not valid JSON.
        SchemaInvalidError: the document is not an N1 graph.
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


def _stem_index(data: dict) -> dict[str, list[str]]:
    """Map each node stem to its sorted node ids (for resolution/candidates)."""
    index: dict[str, list[str]] = {}
    for node in data["nodes"]:
        index.setdefault(node["stem"], []).append(node["id"])
    for ids in index.values():
        ids.sort()
    return index


def _resolve_node(data: dict, stems: dict[str, list[str]], node: str) -> str:
    """Return the canonical node id for a query identifier.

    Matches the exact id first, then a unique stem. A stem matching several
    nodes is an explicit NodeNotFoundError listing the candidates -- the query
    must not pick one arbitrarily.
    """
    if not isinstance(node, str) or not node.strip():
        raise InvalidQueryError("empty node identifier")
    query = node.strip()
    if query in {n["id"] for n in data["nodes"]}:
        return query
    matches = stems.get(query, [])
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise NodeNotFoundError(
            f"node identifier {query!r} is ambiguous; candidates: " + ", ".join(matches)
        )
    raise NodeNotFoundError(f"node not found: {query}")


def _edge_resolution(stems: dict[str, list[str]], edge: dict) -> tuple[str, list[str]]:
    """Return (resolution, candidates) for one edge, from the graph alone."""
    if edge["to"] is not None:
        return "resolved", []
    matches = stems.get(edge["target"], [])
    if len(matches) >= 2:
        return "ambiguous", matches
    return "unresolved", []


def _neighbor_items(
    data: dict, stems: dict[str, list[str]], node_id: str
) -> list[dict]:
    """Build the deterministic neighbor list for *node_id* (incoming first)."""
    items: list[dict] = []
    for edge in data["edges"]:
        if edge["to"] != node_id:
            continue
        resolution, candidates = _edge_resolution(stems, edge)
        items.append(
            {
                "from": edge["from"],
                "to": edge["to"],
                "target": edge["target"],
                "kind": edge["kind"],
                "provenance": edge["provenance"],
                "direction": "incoming",
                "resolution": resolution,
                "candidates": candidates,
            }
        )
    for edge in data["edges"]:
        if edge["from"] != node_id:
            continue
        resolution, candidates = _edge_resolution(stems, edge)
        items.append(
            {
                "from": edge["from"],
                "to": edge["to"],
                "target": edge["target"],
                "kind": edge["kind"],
                "provenance": edge["provenance"],
                "direction": "outgoing",
                "resolution": resolution,
                "candidates": candidates,
            }
        )
    items.sort(
        key=lambda it: (
            0 if it["direction"] == "incoming" else 1,
            it["from"],
            it["target"],
            it["kind"],
        )
    )
    return items


def neighbors(graph: dict, node: str) -> list[dict]:
    """Return the direct neighbors of *node* (both directions), deterministically.

    Raises:
        NodeNotFoundError: the node does not exist (or a stem is ambiguous).
        InvalidQueryError: the identifier is empty.
    """
    stems = _stem_index(graph)
    node_id = _resolve_node(graph, stems, node)
    return _neighbor_items(graph, stems, node_id)


def _adjacency(data: dict) -> dict[str, list[str]]:
    """Resolved-only adjacency, each list sorted and deduplicated."""
    adj: dict[str, set[str]] = {}
    for edge in data["edges"]:
        if edge["to"] is not None:
            adj.setdefault(edge["from"], set()).add(edge["to"])
    return {k: sorted(v) for k, v in adj.items()}


def _all_shortest_paths(
    adj: dict[str, list[str]],
    dist: dict[str, int],
    source: str,
    target: str,
) -> list[list[str]]:
    """All shortest paths from *source* to *target* using the distance map."""
    paths: list[list[str]] = []
    stack: list[tuple[str, list[str]]] = [(source, [source])]
    target_depth = dist[target]
    while stack:
        current, trail = stack.pop()
        if current == target:
            paths.append(trail)
            continue
        for nxt in reversed(adj.get(current, [])):
            if dist.get(nxt) == dist[current] + 1:
                stack.append((nxt, trail + [nxt]))
    return sorted(paths, key=lambda p: tuple(p))


def path(
    graph: dict,
    source: str,
    target: str,
    *,
    max_depth: int = MAX_DEPTH,
    max_nodes: int = MAX_NODES,
) -> dict:
    """Find the shortest path(s) between two nodes using resolved edges only.

    Deterministic BFS. Returns *all* shortest paths (the spec defines no
    tie-break, so none is chosen arbitrarily). ``found`` is ``false`` when no
    path exists, with an explicit reason.

    Raises:
        NodeNotFoundError: a node does not exist (or a stem is ambiguous).
        InvalidQueryError: an identifier is empty.
        LimitExceededError: *max_depth* or *max_nodes* was exceeded.
    """
    stems = _stem_index(graph)
    source_id = _resolve_node(graph, stems, source)
    target_id = _resolve_node(graph, stems, target)

    if source_id == target_id:
        return {
            "found": True,
            "source": source_id,
            "target": target_id,
            "paths": [[source_id]],
            "depth": 0,
            "nodes_visited": 1,
            "multiple_paths": False,
            "notes": [],
        }

    adj = _adjacency(graph)
    dist: dict[str, int] = {source_id: 0}
    queue: deque[str] = deque([source_id])
    nodes_visited = 1
    truncated_by_depth = False
    found_target = False

    while queue:
        current = queue.popleft()
        depth = dist[current]
        if depth >= max_depth:
            if adj.get(current):
                truncated_by_depth = True
            continue
        for nxt in adj.get(current, []):
            if nxt in dist:
                continue
            dist[nxt] = depth + 1
            nodes_visited += 1
            if nodes_visited > max_nodes:
                raise LimitExceededError(
                    f"path search exceeded nodes budget ({max_nodes})"
                )
            if nxt == target_id:
                found_target = True
            queue.append(nxt)

    if not found_target:
        if truncated_by_depth:
            raise LimitExceededError(f"path search exceeded depth budget ({max_depth})")
        return {
            "found": False,
            "source": source_id,
            "target": target_id,
            "paths": [],
            "depth": None,
            "nodes_visited": nodes_visited,
            "multiple_paths": False,
            "notes": ["no path between nodes using resolved edges"],
        }

    shortest = _all_shortest_paths(adj, dist, source_id, target_id)
    return {
        "found": True,
        "source": source_id,
        "target": target_id,
        "paths": shortest,
        "depth": dist[target_id],
        "nodes_visited": nodes_visited,
        "multiple_paths": len(shortest) > 1,
        "notes": [],
    }


def explain(graph: dict, node: str) -> dict:
    """Explain a node's neighborhood from the graph alone.

    Raises:
        NodeNotFoundError: the node does not exist (or a stem is ambiguous).
        InvalidQueryError: the identifier is empty.
    """
    stems = _stem_index(graph)
    node_id = _resolve_node(graph, stems, node)
    node_doc = next(n for n in graph["nodes"] if n["id"] == node_id)
    relations = _neighbor_items(graph, stems, node_id)
    resolved = sum(1 for r in relations if r["resolution"] == "resolved")
    unresolved = sum(1 for r in relations if r["resolution"] == "unresolved")
    ambiguous = sum(1 for r in relations if r["resolution"] == "ambiguous")
    return {
        "node": {
            "id": node_doc["id"],
            "stem": node_doc["stem"],
            "title": node_doc.get("title"),
            "type": node_doc.get("type"),
            "tags": node_doc.get("tags", []),
        },
        "relations": relations,
        "summary": {
            "incoming": sum(1 for r in relations if r["direction"] == "incoming"),
            "outgoing": sum(1 for r in relations if r["direction"] == "outgoing"),
            "resolved": resolved,
            "unresolved": unresolved,
            "ambiguous": ambiguous,
        },
    }


# --- CLI ------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Query a graph.json deterministically (N2). Read-only."
    )
    parser.add_argument(
        "--graph",
        type=Path,
        default=DEFAULT_GRAPH,
        help=f"Path to graph.json (default: {DEFAULT_GRAPH}).",
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root. When given, graph.json is freshness-gated before "
        "querying (a stale graph is refused, exit 10).",
    )
    parser.add_argument(
        "--telemetry",
        type=Path,
        default=None,
        help=f"JSONL for graph_query events (default: {DEFAULT_TELEMETRY}).",
    )
    parser.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Disable telemetry entirely.",
    )
    parser.add_argument(
        "--max-depth",
        type=int,
        default=MAX_DEPTH,
        help=f"Path depth budget (default: {MAX_DEPTH}).",
    )
    parser.add_argument(
        "--max-nodes",
        type=int,
        default=MAX_NODES,
        help=f"Path node-visit budget (default: {MAX_NODES}).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_neighbors = subparsers.add_parser("neighbors", help="Direct neighbors of a node.")
    p_neighbors.add_argument("node", help="Node id or unique stem.")

    p_path = subparsers.add_parser("path", help="Shortest path(s) between two nodes.")
    p_path.add_argument("source", help="Source node id or unique stem.")
    p_path.add_argument("target", help="Target node id or unique stem.")

    p_explain = subparsers.add_parser("explain", help="Neighborhood of a node.")
    p_explain.add_argument("node", help="Node id or unique stem.")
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
            agent="navi-query",
            model="n/a",
        )
    except OSError as exc:
        raise TelemetryError(
            f"cannot write telemetry at {telemetry_path}: {exc}"
        ) from exc


def _query_key(args: argparse.Namespace) -> str:
    """A stable, hashable key for the query (no node content included)."""
    if args.command == "neighbors":
        return f"neighbors:{args.node}"
    if args.command == "path":
        return f"path:{args.source}:{args.target}:{args.max_depth}:{args.max_nodes}"
    return f"explain:{args.node}"


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    telemetry_path: Path | None = None
    if not args.no_telemetry:
        telemetry_path = args.telemetry or DEFAULT_TELEMETRY

    query_key = _query_key(args)
    query_hash = content_sha256(query_key)
    started = time.perf_counter()

    try:
        if telemetry_path is not None:
            _emit(
                telemetry_path,
                "graph_query_started",
                payload={"query_type": args.command, "query_hash": query_hash},
            )
        if args.vault is not None:
            # Lazy import: graph_freshness imports load_graph from this module,
            # so importing it at module level would be circular.
            from src.graph_freshness import check_freshness

            freshness = check_freshness(args.vault, args.graph)
            if freshness.status == "stale":
                if telemetry_path is not None:
                    try:
                        _emit(
                            telemetry_path,
                            "graph_query_failed",
                            payload={
                                "query_type": args.command,
                                "query_hash": query_hash,
                                "error": "graph_stale",
                                "reason": freshness.reason,
                                "duration_ms": int(
                                    (time.perf_counter() - started) * 1000
                                ),
                            },
                            result_status="failed",
                        )
                    except GraphQueryError:
                        pass
                print(f"Error (graph_stale): {freshness.reason}", file=sys.stderr)
                return GRAPH_STALE_EXIT_CODE
        graph = load_graph(args.graph)
        if args.command == "neighbors":
            result = neighbors(graph, args.node)
            payload = {
                "query_type": args.command,
                "query_hash": query_hash,
                "node": args.node,
                "result_count": len(result),
            }
        elif args.command == "path":
            result = path(
                graph,
                args.source,
                args.target,
                max_depth=args.max_depth,
                max_nodes=args.max_nodes,
            )
            payload = {
                "query_type": args.command,
                "query_hash": query_hash,
                "source": args.source,
                "target": args.target,
                "found": result["found"],
                "depth": result["depth"],
                "nodes_visited": result["nodes_visited"],
            }
        else:  # explain
            result = explain(graph, args.node)
            payload = {
                "query_type": args.command,
                "query_hash": query_hash,
                "node": args.node,
                "relation_count": len(result["relations"]),
            }
        payload["duration_ms"] = int((time.perf_counter() - started) * 1000)
        if telemetry_path is not None:
            _emit(
                telemetry_path,
                "graph_query_finished",
                payload=payload,
            )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
        return 0
    except GraphQueryError as exc:
        if telemetry_path is not None:
            try:
                _emit(
                    telemetry_path,
                    "graph_query_failed",
                    payload={
                        "query_type": args.command,
                        "query_hash": query_hash,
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
