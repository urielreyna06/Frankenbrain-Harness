"""N4 -- deterministic static code graph (NaVi-Index over the repo).

Read-only bridge. Parses every ``.py`` file under ``src/`` and ``tests/`` with
the stdlib ``ast`` module and emits a deterministic ``code_graph.json``
(derived, reconstructible artifact -- spec ``10_Specs/spec-knowledge-graph.md``,
N4 row). The code graph is the repo half of the graph that N1 builds for the
vault; both live under ``.frankenbrain/``.

Contract locked by ``tests/test_code_graph.py``:

- File nodes are repo-relative POSIX paths of ``.py`` files under ``src/`` and
  ``tests/``; identity is the relpath. ``kind`` is ``module`` for ``src/``
  files and ``test`` for ``tests/`` files.
- Callable nodes represent module-level functions (``<module>:<func>``,
  ``kind: "function"``) and class methods (``<module>:<Class>.<method>``,
  ``kind: "method"``), linked to their defining module via ``file`` and a
  ``defines`` edge.
- ``import`` edges connect a module to a module it imports (resolved to a
  repo file). When the importing file lives under ``tests/`` and the target
  under ``src/``, the edge kind is ``test-covers`` instead of ``import``.
- ``calls`` edges connect a caller node to a callee function node only for
  direct, statically resolvable calls (same-module ``func()``, imported
  ``module.func()`` / ``alias.func()``, and ``from x import func; func()``).
  Dynamic or object-attribute calls (``obj.m()``, ``getattr(...)()``) are
  skipped.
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
            rel_path = path.relative_to(root_path)
            if any(
                part in _SKIP_DIRS or part.startswith(".") for part in rel_path.parts
            ):
                continue
            rel = rel_path.as_posix()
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


def _edges_for_tree(
    rel: str,
    tree: ast.Module,
    known: dict[str, str],
) -> list[dict]:
    """Import/test-covers edges emitted by one parsed AST, deduplicated."""
    importing_module = _module_of(rel)
    edges: dict[tuple[str, str, str, str], dict] = {}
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


def _edges_for_file(
    rel: str,
    content: str,
    known: dict[str, str],
) -> list[dict]:
    """Import/test-covers edges emitted by one file, deduplicated."""
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return []
    return _edges_for_tree(rel, tree, known)


def _add_edge(
    edges: dict[tuple[str, str, str, str], dict],
    from_rel: str,
    to_rel: str,
    target: str,
    kind: str | None = None,
) -> None:
    edge_kind = (
        kind
        if kind is not None
        else (
            "test-covers"
            if from_rel.startswith("tests/") and to_rel.startswith("src/")
            else "import"
        )
    )
    key = (from_rel, to_rel, edge_kind, target)
    if key not in edges:
        edges[key] = {
            "from": from_rel,
            "to": to_rel,
            "target": target,
            "kind": edge_kind,
            "provenance": "EXTRACTED",
        }


_TRY_NODES: tuple[type[ast.AST], ...] = (
    (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)
)
_COMPOUND_SCOPE_NODES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
)


def _collect_definitions(
    rel: str,
    mod: str,
    body: list[ast.stmt],
    *,
    class_prefix: str,
    nodes_by_id: dict[str, dict],
    defines_edges: dict[tuple[str, str, str, str], dict],
    module_defs: dict[str, dict[str, str]],
    callables: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]],
) -> None:
    """Collect module-level functions and class methods from *body*."""
    for stmt in body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not class_prefix:
                qualname = stmt.name
                kind = "function"
                fn_id = f"{mod}:{qualname}"
                module_defs.setdefault(mod, {})[stmt.name] = fn_id
            else:
                qualname = f"{class_prefix}.{stmt.name}"
                kind = "method"
                fn_id = f"{mod}:{qualname}"
            if fn_id not in nodes_by_id:
                nodes_by_id[fn_id] = {
                    "id": fn_id,
                    "module": mod,
                    "name": qualname,
                    "file": rel,
                    "kind": kind,
                }
            _add_edge(defines_edges, rel, fn_id, fn_id, kind="defines")
            callables.append((fn_id, stmt))
        elif isinstance(stmt, ast.ClassDef):
            next_prefix = f"{class_prefix}.{stmt.name}" if class_prefix else stmt.name
            _collect_definitions(
                rel,
                mod,
                stmt.body,
                class_prefix=next_prefix,
                nodes_by_id=nodes_by_id,
                defines_edges=defines_edges,
                module_defs=module_defs,
                callables=callables,
            )
        elif isinstance(stmt, _COMPOUND_SCOPE_NODES):
            _collect_definitions(
                rel,
                mod,
                stmt.body,
                class_prefix=class_prefix,
                nodes_by_id=nodes_by_id,
                defines_edges=defines_edges,
                module_defs=module_defs,
                callables=callables,
            )
            orelse = getattr(stmt, "orelse", None)
            if orelse:
                _collect_definitions(
                    rel,
                    mod,
                    orelse,
                    class_prefix=class_prefix,
                    nodes_by_id=nodes_by_id,
                    defines_edges=defines_edges,
                    module_defs=module_defs,
                    callables=callables,
                )
        elif isinstance(stmt, _TRY_NODES):
            for branch in (
                stmt.body,
                stmt.orelse,
                stmt.finalbody,
                *(handler.body for handler in stmt.handlers),
            ):
                if branch:
                    _collect_definitions(
                        rel,
                        mod,
                        branch,
                        class_prefix=class_prefix,
                        nodes_by_id=nodes_by_id,
                        defines_edges=defines_edges,
                        module_defs=module_defs,
                        callables=callables,
                    )


def _register_import_stmt(
    stmt: ast.Import | ast.ImportFrom,
    importing_module: str,
    known: dict[str, str],
    imported_modules: dict[str, str],
    imported_symbols: dict[str, tuple[str, str]],
) -> None:
    """Record repo-resolvable module/symbol bindings from an import statement."""
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            resolved = _resolve_module(alias.name, known, exact=True)
            if resolved is not None:
                local_name = alias.asname or alias.name
                imported_modules[local_name] = _module_of(resolved)
    elif isinstance(stmt, ast.ImportFrom):
        if stmt.level > 0:
            pkg = _base_module(importing_module, stmt.level)
            if stmt.module:
                target_base = f"{pkg}.{stmt.module}" if pkg else stmt.module
            else:
                target_base = pkg
        else:
            target_base = stmt.module or ""
        for alias in stmt.names:
            if alias.name == "*":
                continue
            local_name = alias.asname or alias.name
            sub = f"{target_base}.{alias.name}" if target_base else alias.name
            sub_resolved = _resolve_module(sub, known, exact=True)
            if sub_resolved is not None:
                imported_modules[local_name] = _module_of(sub_resolved)
                continue
            if target_base:
                base_resolved = _resolve_module(target_base, known, exact=True)
                if base_resolved is not None:
                    imported_symbols[local_name] = (
                        _module_of(base_resolved),
                        alias.name,
                    )


def _collect_module_imports(
    body: list[ast.stmt],
    importing_module: str,
    known: dict[str, str],
    imported_modules: dict[str, str],
    imported_symbols: dict[str, tuple[str, str]],
) -> None:
    """Collect import bindings active at module scope (skipping function/class bodies)."""
    for stmt in body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            _register_import_stmt(
                stmt, importing_module, known, imported_modules, imported_symbols
            )
        elif isinstance(stmt, _COMPOUND_SCOPE_NODES):
            _collect_module_imports(
                stmt.body, importing_module, known, imported_modules, imported_symbols
            )
            orelse = getattr(stmt, "orelse", None)
            if orelse:
                _collect_module_imports(
                    orelse, importing_module, known, imported_modules, imported_symbols
                )
        elif isinstance(stmt, _TRY_NODES):
            for branch in (
                stmt.body,
                stmt.orelse,
                stmt.finalbody,
                *(handler.body for handler in stmt.handlers),
            ):
                if branch:
                    _collect_module_imports(
                        branch,
                        importing_module,
                        known,
                        imported_modules,
                        imported_symbols,
                    )


def _dotted_name(node: ast.AST) -> list[str] | None:
    """Return dotted name parts for a pure ``Name(.attr)*`` chain, or ``None``."""
    parts: list[str] = []
    cur: ast.AST = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if not isinstance(cur, ast.Name):
        return None
    parts.append(cur.id)
    parts.reverse()
    return parts


def _arg_names(args: ast.arguments) -> set[str]:
    names = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def _local_shadows(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Return local names that shadow module-level bindings in *fn_node*.

    Conservative: any local rebinding drops the edge (a missed edge is
    acceptable, a false edge is not). Covers parameters, nested def/class
    names and their parameters, every ``ast.Name`` in ``Store`` context
    (assign/augassign, for/async-for and comprehension targets, with-as,
    walrus, ``AnnAssign``), ``except ... as`` names, lambda arguments,
    pattern-capture names, and ``nonlocal`` names (which bind an enclosing
    scope, not the module). A name declared ``global`` is still included if it
    is reassigned (``ast.Store``) inside the function, so ``global x; x = otra;
    x()`` does not emit a false edge to the original module-level ``def x``;
    a bare ``global x; x()`` without reassignment is not stored and keeps its
    edge.
    """
    names: set[str] = _arg_names(fn_node.args)
    match_as = getattr(ast, "MatchAs", None)
    match_star = getattr(ast, "MatchStar", None)
    match_mapping = getattr(ast, "MatchMapping", None)
    for stmt in fn_node.body:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Nonlocal):
                names.update(child.names)
            elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                names.add(child.id)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.add(child.name)
                names.update(_arg_names(child.args))
            elif isinstance(child, ast.ClassDef):
                names.add(child.name)
            elif isinstance(child, ast.Lambda):
                names.update(_arg_names(child.args))
            elif isinstance(child, ast.ExceptHandler):
                if child.name:
                    names.add(child.name)
            elif match_as is not None and isinstance(child, match_as):
                if child.name:
                    names.add(child.name)
            elif match_star is not None and isinstance(child, match_star):
                if child.name:
                    names.add(child.name)
            elif match_mapping is not None and isinstance(child, match_mapping):
                if child.rest:
                    names.add(child.rest)
    return names


def _import_from_target_base(stmt: ast.ImportFrom, importing_module: str) -> str:
    if stmt.level > 0:
        pkg = _base_module(importing_module, stmt.level)
        if stmt.module:
            return f"{pkg}.{stmt.module}" if pkg else stmt.module
        return pkg
    return stmt.module or ""


def _local_import_resolves(
    stmt: ast.Import | ast.ImportFrom,
    alias: ast.alias,
    importing_module: str,
    known: dict[str, str],
) -> bool:
    """Whether one local import alias resolves to a repo module/symbol."""
    if isinstance(stmt, ast.Import):
        return _resolve_module(alias.name, known, exact=True) is not None
    if alias.name == "*":
        return False
    target_base = _import_from_target_base(stmt, importing_module)
    sub = f"{target_base}.{alias.name}" if target_base else alias.name
    if _resolve_module(sub, known, exact=True) is not None:
        return True
    return bool(target_base) and (
        _resolve_module(target_base, known, exact=True) is not None
    )


def _import_binding_names(
    stmt: ast.Import | ast.ImportFrom, alias: ast.alias
) -> tuple[str, str]:
    """(plain binding name, imported-modules dict key) for one alias."""
    if isinstance(stmt, ast.Import):
        return (alias.asname or alias.name.split(".")[0], alias.asname or alias.name)
    return (alias.asname or alias.name, alias.asname or alias.name)


def _resolve_direct_call(
    call: ast.Call,
    mod: str,
    module_defs: dict[str, dict[str, str]],
    imported_modules: dict[str, str],
    imported_symbols: dict[str, tuple[str, str]],
    shadows: set[str],
) -> str | None:
    """Resolve a direct, statically known call to a callee node id, or ``None``."""
    func = call.func
    if isinstance(func, ast.Name):
        name = func.id
        if name in shadows:
            return None
        if name in imported_symbols:
            target_mod, orig_name = imported_symbols[name]
            return module_defs.get(target_mod, {}).get(orig_name)
        return module_defs.get(mod, {}).get(name)
    if isinstance(func, ast.Attribute):
        parts = _dotted_name(func)
        if parts is None or len(parts) < 2:
            return None
        if parts[0] in shadows:
            return None
        prefix = ".".join(parts[:-1])
        attr = parts[-1]
        target_mod = imported_modules.get(prefix)
        if target_mod is None:
            return None
        return module_defs.get(target_mod, {}).get(attr)
    return None


def _iter_calls_excluding_defs(nodes: list[ast.stmt]) -> list[ast.Call]:
    """Collect ``ast.Call`` nodes in *nodes* without descending into function bodies."""
    calls: list[ast.Call] = []
    stack: list[ast.AST] = list(nodes)
    while stack:
        current = stack.pop()
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(current, ast.Call):
            calls.append(current)
        stack.extend(ast.iter_child_nodes(current))
    return calls


def _call_edges_for_file(
    rel: str,
    tree: ast.Module,
    known: dict[str, str],
    module_defs: dict[str, dict[str, str]],
    callables: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]],
) -> list[dict]:
    """Extract direct ``calls`` edges emitted by one file, deduplicated."""
    mod = _module_of(rel)
    base_imp_mods: dict[str, str] = {}
    base_imp_syms: dict[str, tuple[str, str]] = {}
    _collect_module_imports(tree.body, mod, known, base_imp_mods, base_imp_syms)
    # Same-module top-level definitions take precedence over module-level imports.
    for local_def_name in module_defs.get(mod, {}):
        base_imp_syms.pop(local_def_name, None)

    call_edges: dict[tuple[str, str, str, str], dict] = {}

    for call in _iter_calls_excluding_defs(tree.body):
        callee = _resolve_direct_call(
            call, mod, module_defs, base_imp_mods, base_imp_syms, set()
        )
        if callee is not None:
            _add_edge(call_edges, rel, callee, callee, kind="calls")

    for caller_id, fn_node in callables:
        imp_mods = dict(base_imp_mods)
        imp_syms = dict(base_imp_syms)
        shadows = _local_shadows(fn_node)
        rebound_names: set[str] = set()
        unresolved_import_names: set[str] = set()
        for stmt in fn_node.body:
            for child in ast.walk(stmt):
                if isinstance(child, (ast.Import, ast.ImportFrom)):
                    for alias in child.names:
                        if isinstance(child, ast.ImportFrom) and alias.name == "*":
                            continue
                        binding, dict_key = _import_binding_names(child, alias)
                        if _local_import_resolves(child, alias, mod, known):
                            rebound_names.update((binding, dict_key))
                        else:
                            unresolved_import_names.update((binding, dict_key))
                    _register_import_stmt(child, mod, known, imp_mods, imp_syms)
        # A resolving local import rebinds the name; an unresolved one
        # shadows any module-level binding (conservative: drop the edge).
        effective_shadows = (shadows - rebound_names) | unresolved_import_names
        for name in unresolved_import_names - rebound_names:
            imp_syms.pop(name, None)
            imp_mods.pop(name, None)
        for stmt in fn_node.body:
            for child in ast.walk(stmt):
                if isinstance(child, ast.Call):
                    callee = _resolve_direct_call(
                        child,
                        mod,
                        module_defs,
                        imp_mods,
                        imp_syms,
                        effective_shadows,
                    )
                    if callee is not None:
                        _add_edge(call_edges, caller_id, callee, callee, kind="calls")

    return sorted(
        call_edges.values(),
        key=lambda e: (e["from"], e["to"], e["kind"], e["target"]),
    )


def build_code_graph(files: dict[str, str]) -> dict:
    """Turn ``{relpath: content}`` into the deterministic code graph document.

    Pure function: no I/O, no timestamps, stable node/edge order, every edge
    ``EXTRACTED``. Imports that do not resolve to a repo module are dropped.
    """
    known = _known_modules(files)
    nodes_by_id: dict[str, dict] = {
        rel: {
            "id": rel,
            "module": _module_of(rel),
            "kind": _kind_of(rel),
        }
        for rel in sorted(files)
    }
    trees: dict[str, ast.Module] = {}
    defines_edges: dict[tuple[str, str, str, str], dict] = {}
    module_defs: dict[str, dict[str, str]] = {}
    callables_by_file: dict[
        str, list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]
    ] = {}

    for rel in sorted(files):
        try:
            tree = ast.parse(files[rel])
        except SyntaxError:
            continue
        trees[rel] = tree
        callables: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
        _collect_definitions(
            rel,
            _module_of(rel),
            tree.body,
            class_prefix="",
            nodes_by_id=nodes_by_id,
            defines_edges=defines_edges,
            module_defs=module_defs,
            callables=callables,
        )
        callables_by_file[rel] = callables

    nodes = [nodes_by_id[node_id] for node_id in sorted(nodes_by_id)]
    edges: list[dict] = list(defines_edges.values())
    for rel in sorted(trees):
        tree = trees[rel]
        edges.extend(_edges_for_tree(rel, tree, known))
        edges.extend(
            _call_edges_for_file(
                rel, tree, known, module_defs, callables_by_file.get(rel, [])
            )
        )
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


def _matching_nodes(graph: dict, query: str) -> list[dict]:
    """Find nodes matching *query* by exact id, qualified name, or bare name."""
    target = query.strip()
    if not target:
        raise ValueError("empty query name")
    by_id = {node["id"]: node for node in graph["nodes"]}
    if target in by_id:
        return [by_id[target]]
    allow_bare = ":" not in target and "." not in target
    matches: list[dict] = []
    for node in graph["nodes"]:
        if node.get("kind") not in ("function", "method"):
            continue
        name = node.get("name", "")
        if name == target or (allow_bare and name.rsplit(".", 1)[-1] == target):
            matches.append(node)
    matches.sort(key=lambda n: n["id"])
    return matches


def query_callers(graph: dict, name: str) -> dict:
    """Return callers of *name* (matched by function name or full id)."""
    matched = _matching_nodes(graph, name)
    matched_ids = {node["id"] for node in matched}
    by_id = {node["id"]: node for node in graph["nodes"]}
    callers: list[dict] = []
    for edge in graph["edges"]:
        if edge["kind"] != "calls" or edge["to"] not in matched_ids:
            continue
        caller_node = by_id.get(edge["from"], {})
        callers.append(
            {
                "caller": edge["from"],
                "callee": edge["to"],
                "module": caller_node.get("module", ""),
                "file": caller_node.get("file", caller_node.get("id", "")),
                "kind": caller_node.get("kind", ""),
            }
        )
    callers.sort(key=lambda item: (item["caller"], item["callee"]))
    return {
        "query": name.strip(),
        "direction": "callers",
        "matched_nodes": [node["id"] for node in matched],
        "callers": callers,
    }


def query_callees(graph: dict, name: str) -> dict:
    """Return functions called by *name* (matched by function name or full id)."""
    matched = _matching_nodes(graph, name)
    matched_ids = {node["id"] for node in matched}
    by_id = {node["id"]: node for node in graph["nodes"]}
    callees: list[dict] = []
    for edge in graph["edges"]:
        if edge["kind"] != "calls" or edge["from"] not in matched_ids:
            continue
        callee_node = by_id.get(edge["to"], {})
        callees.append(
            {
                "caller": edge["from"],
                "callee": edge["to"],
                "module": callee_node.get("module", ""),
                "file": callee_node.get("file", callee_node.get("id", "")),
                "kind": callee_node.get("kind", ""),
            }
        )
    callees.sort(key=lambda item: (item["callee"], item["caller"]))
    return {
        "query": name.strip(),
        "direction": "callees",
        "matched_nodes": [node["id"] for node in matched],
        "callees": callees,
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
        if graph["summary"]["nodes"] > max_nodes:
            raise ValueError(
                f"index budget exceeded: {graph['summary']['nodes']} nodes > {max_nodes} (--max-nodes)"
            )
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
        description="Index src/ and tests/ into a deterministic code_graph.json (N4) or query call edges."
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
    query_group = parser.add_mutually_exclusive_group()
    query_group.add_argument(
        "--callers",
        metavar="NAME",
        default=None,
        help="Print JSON of direct callers of NAME (function name or full node id).",
    )
    query_group.add_argument(
        "--callees",
        metavar="NAME",
        default=None,
        help="Print JSON of direct callees of NAME (function name or full node id).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    root = Path(args.root)

    if args.callers is not None or args.callees is not None:
        try:
            _require_usable_root(root)
            graph = build_code_graph(load_python_files(root))
            if args.callers is not None:
                result = query_callers(graph, args.callers)
            else:
                result = query_callees(graph, args.callees)
        except (ValueError, OSError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False))
        return 0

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
