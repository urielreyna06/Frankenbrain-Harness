"""N4 -- deterministic static code graph (NaVi-Index over the repo).

Read-only bridge. Parses every ``.py`` file under ``src/`` and ``tests/`` with
the stdlib ``ast`` module and emits a deterministic ``code_graph.json``
(derived, reconstructible artifact -- spec ``10_Specs/spec-knowledge-graph.md``,
N4 row). The code graph is the repo half of the graph that N1 builds for the
vault; both live under ``.frankenbrain/``.

Contract locked by ``tests/test_code_graph.py``:

- Nodes are repo-relative POSIX paths of ``.py`` files under ``src/`` and
  ``tests/``; identity is the relpath. ``kind`` is ``module`` for ``src/``
  files and ``test`` for ``tests/`` files.
- ``import`` edges connect a module to a module it imports (resolved to a
  repo file). When the importing file lives under ``tests/`` and the target
  under ``src/``, the edge kind is ``test-covers`` instead of ``import``.
- Every edge carries ``provenance: "EXTRACTED"``. There is no inferred pass
  in N4, so ``edges_inferred`` is always 0 by construction.
- Imports that do not resolve to a repo module (stdlib, third-party, bare
  fallback names) are dropped: no node, no edge.
- ``code_graph.json`` is byte-deterministic: sorted nodes/edges, sorted keys,
  no timestamps, ``ensure_ascii=False``. Indexing twice yields identical bytes.

Telemetry uses the canonical envelope from ``telemetry``
(``graph_index_started`` / ``graph_index_finished``).
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
import time
from pathlib import Path

try:
    from src.telemetry import emit_event
except ImportError:  # pragma: no cover - direct-invocation fallback
    from telemetry import emit_event  # type: ignore[no-redef]

SCHEMA_VERSION = 1

#: Budget: nodes above this abort the index with an explicit error (spec SS9:
#: "grafo que crece sin cota"). Mirrors N1's budget.
MAX_NODES = 100_000

#: Directories never indexed, even under src/ or tests/.
_SKIP_DIRS = {"__pycache__"}


def _module_of(relpath: str) -> str:
    """Dotted module name for a repo-relative ``.py`` path."""
    if relpath.endswith("/__init__.py"):
        return relpath[: -len("/__init__.py")].replace("/", ".")
    return relpath[: -len(".py")].replace("/", ".")


def _kind_of(relpath: str) -> str:
    """``module`` for ``src/`` files, ``test`` for ``tests/`` files."""
    return "module" if relpath.startswith("src/") else "test"


def load_python_files(root: str | Path) -> dict[str, str]:
    """Return ``{repo-relative path: content}`` for ``.py`` files under
    ``src/`` and ``tests/``. Read-only; skips ``__pycache__`` and dot-dirs."""
    root_path = Path(root)
    files: dict[str, str] = {}
    for base in ("src", "tests"):
        base_dir = root_path / base
        if not base_dir.is_dir():
            continue
        for path in sorted(base_dir.rglob("*.py")):
            if any(part in _SKIP_DIRS or part.startswith(".") for part in path.parts):
                continue
            rel = path.relative_to(root_path).as_posix()
            files[rel] = path.read_text(encoding="utf-8")
    return files


def _known_modules(files: dict[str, str]) -> dict[str, str]:
    """Map dotted module name -> repo-relative path for every indexed file."""
    known: dict[str, str] = {}
    for rel in files:
        known[_module_of(rel)] = rel
    return known


def _resolve_module(
    module: str,
    known: dict[str, str],
    *,
    exact: bool = False,
) -> str | None:
    """Resolve a dotted module name to a repo-relative path.

    Exact match first; otherwise the longest known prefix (``import a.b.c``
    where only ``a`` is a repo package still resolves to ``a``). With
    ``exact=True`` only the exact match counts -- used for the submodule
    candidate of ``from base import name``, where a prefix match would
    misread an attribute as a submodule. ``None`` when nothing resolves --
    the import is external and is dropped.
    """
    if module in known:
        return known[module]
    if exact:
        return None
    parts = module.split(".")
    for i in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:i])
        if prefix in known:
            return known[prefix]
    return None


def _base_module(importing_module: str, level: int) -> str:
    """Package of *importing_module* minus *level* levels (for relative imports)."""
    parts = importing_module.split(".")
    if level <= 0:
        return ""
    return ".".join(parts[: max(0, len(parts) - level)])


def _resolve_import_from(
    base: str,
    name: str,
    known: dict[str, str],
) -> tuple[str, str] | None:
    """Resolve one ``from <base> import <name>`` to a repo-relative path.

    Tries ``<base>.<name>`` (submodule) first, then ``<base>`` (attribute of a
    package). Returns ``(relpath, resolved_module_name)`` or ``None`` when
    neither resolves.
    """
    for candidate in (f"{base}.{name}" if base else name, base):
        if not candidate:
            continue
        resolved = _resolve_module(candidate, known, exact=True)
        if resolved is not None:
            return resolved, candidate
    return None


def _edges_for_file(
    rel: str,
    content: str,
    known: dict[str, str],
) -> list[dict]:
    """Import/test-covers edges emitted by one file, deduplicated."""
    importing_module = _module_of(rel)
    edges: dict[tuple[str, str, str], dict] = {}
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                resolved = _resolve_module(alias.name, known)
                if resolved is not None:
                    _add_edge(edges, rel, resolved, alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = _base_module(importing_module, node.level)
                if node.module:
                    resolved = _resolve_module(f"{base}.{node.module}", known)
                    if resolved is not None:
                        _add_edge(edges, rel, resolved, f"{base}.{node.module}")
                else:
                    # ``from . import x`` -- each imported name is a submodule.
                    for alias in node.names:
                        resolved = _resolve_import_from(base, alias.name, known)
                        if resolved is not None:
                            _add_edge(edges, rel, resolved[0], resolved[1])
            else:
                base = node.module or ""
                for alias in node.names:
                    resolved = _resolve_import_from(base, alias.name, known)
                    if resolved is not None:
                        _add_edge(edges, rel, resolved[0], resolved[1])
    return sorted(
        edges.values(), key=lambda e: (e["from"], e["to"], e["kind"], e["target"])
    )


def _add_edge(
    edges: dict[tuple[str, str, str], dict],
    from_rel: str,
    to_rel: str,
    target: str,
) -> None:
    kind = (
        "test-covers"
        if from_rel.startswith("tests/") and to_rel.startswith("src/")
        else "import"
    )
    key = (from_rel, to_rel, kind, target)
    if key not in edges:
        edges[key] = {
            "from": from_rel,
            "to": to_rel,
            "target": target,
            "kind": kind,
            "provenance": "EXTRACTED",
        }


def build_code_graph(files: dict[str, str]) -> dict:
    """Turn ``{relpath: content}`` into the deterministic code graph document.

    Pure function: no I/O, no timestamps, stable node/edge order, every edge
    ``EXTRACTED``. Imports that do not resolve to a repo module are dropped.
    """
    known = _known_modules(files)
    nodes = [
        {
            "id": rel,
            "module": _module_of(rel),
            "kind": _kind_of(rel),
        }
        for rel in sorted(files)
    ]
    edges: list[dict] = []
    for rel in sorted(files):
        edges.extend(_edges_for_file(rel, files[rel], known))
    edges.sort(key=lambda e: (e["from"], e["to"], e["kind"], e["target"]))
    return {
        "schema_version": SCHEMA_VERSION,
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


def _require_usable_root(root: Path) -> None:
    if not root.exists():
        raise ValueError(f"repo root does not exist: {root}")
    if not root.is_dir():
        raise ValueError(f"repo root is not a directory: {root}")


def index_code(
    root: str | Path,
    *,
    out: str | Path | None = None,
    telemetry: str | Path | None = None,
    max_nodes: int = MAX_NODES,
) -> dict:
    """Index *root*, write ``code_graph.json``, and return the graph document.

    *out* defaults to ``<root>/.frankenbrain/code_graph.json`` (spec SS3:
    derived artifacts live in ``.frankenbrain/``, outside the taxonomy).
    *telemetry* enables the canonical ``graph_index_started`` /
    ``graph_index_finished`` events; ``None`` disables telemetry entirely.

    Raises:
        ValueError: the repo root is missing/not a directory, or *max_nodes*
            is exceeded.
    """
    root_path = Path(root)
    _require_usable_root(root_path)

    if telemetry is not None:
        emit_event(
            Path(telemetry),
            "graph_index_started",
            runtime="local-cli",
            agent="code-graph",
            model="n/a",
        )

    started = time.perf_counter()
    try:
        files = load_python_files(root_path)
        if len(files) > max_nodes:
            raise ValueError(
                f"index budget exceeded: {len(files)} files > {max_nodes} (--max-nodes)"
            )
        graph = build_code_graph(files)
    except BaseException:
        if telemetry is not None:
            emit_event(
                Path(telemetry),
                "graph_index_finished",
                payload={"error": "index_failed"},
                result_status="failed",
                runtime="local-cli",
                agent="code-graph",
                model="n/a",
            )
        raise
    duration_ms = int((time.perf_counter() - started) * 1000)

    out_path = (
        Path(out)
        if out is not None
        else root_path / ".frankenbrain" / "code_graph.json"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(graph, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    out_path.write_text(text, encoding="utf-8")

    if telemetry is not None:
        emit_event(
            Path(telemetry),
            "graph_index_finished",
            payload={
                "nodes": graph["summary"]["nodes"],
                "edges": graph["summary"]["edges"],
                "edges_extracted": graph["summary"]["edges_extracted"],
                "edges_inferred": 0,
                "duration_ms": duration_ms,
            },
            runtime="local-cli",
            agent="code-graph",
            model="n/a",
        )
    return graph


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Index src/ and tests/ into a deterministic code_graph.json (N4)."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Repo root directory (default: current directory).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output path for code_graph.json (default: <root>/.frankenbrain/code_graph.json).",
    )
    parser.add_argument(
        "--telemetry",
        type=Path,
        default=None,
        help="JSONL path for graph_index events (default: "
        "<root>/.frankenbrain/telemetry.jsonl).",
    )
    parser.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Disable telemetry entirely.",
    )
    parser.add_argument(
        "--max-nodes",
        type=int,
        default=MAX_NODES,
        help=f"Index budget (default: {MAX_NODES}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    root = Path(args.root)
    telemetry: Path | None = None
    if not args.no_telemetry:
        telemetry = args.telemetry or root / ".frankenbrain" / "telemetry.jsonl"

    try:
        graph = index_code(
            root,
            out=args.out,
            telemetry=telemetry,
            max_nodes=args.max_nodes,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    summary = graph["summary"]
    print(
        f"indexed: nodes={summary['nodes']} edges={summary['edges']} "
        f"edges_extracted={summary['edges_extracted']} "
        f"edges_inferred={summary['edges_inferred']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
