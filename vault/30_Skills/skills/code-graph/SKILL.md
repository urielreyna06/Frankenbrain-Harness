---
name: code-graph
description: Use when mapping Python call graphs, who calls what, or module dependencies (quién llama a qué, qué módulos llaman a una función y cómo se conectan, grafo de llamadas, dependencias entre módulos) with src.code_graph
tags:
  - call-graph
  - grafo-llamadas
  - llaman
  - modulos
  - dependencias
  - conectan
do_not_trigger:
  - "vault note graph or broken wikilinks"
  - "grafo de notas del vault o wikilinks rotos"
  - "literal text search across files with grep"
  - "busqueda literal de texto o regex con grep"
dependencies:
  - [[spec-knowledge-graph]]
---

# Code Graph

Deterministic, read-only static code graph over `src/` and `tests/` powered by
Python's stdlib `ast` module (`src/code_graph.py`).

It indexes module and test files, module-level functions (`src.mod:func`),
class methods (`src.mod:Class.method`), `import` / `test-covers` / `defines`
edges, and direct statically resolvable `calls` edges (`provenance: "EXTRACTED"`,
`edges_inferred: 0`).

## When to Use

- Answering who calls a function (`--callers`) or what a function calls (`--callees`).
- Checking which modules import or depend on another module, or how modules connect.
- Regenerating `.frankenbrain/code_graph.json` deterministically from `src/` and `tests/`.

## When NOT to Use

| Instead of `code-graph` | Use |
| --- | --- |
| Vault note graph, backlinks, or broken `[[wikilinks]]` | `python -m src.vault_graph` or `vault-metadata-audit` |
| Literal text or regex search across arbitrary files | `grep` / `rg` / `Select-String` |
| Guided narrative onboarding walkthrough | `code-tour` |

## Commands

Query direct callers of a function (by bare name or full node id):

```bash
python -m src.code_graph --callers build_child_env
python -m src.code_graph --callers src.child_env:build_child_env --root .
```

Query direct callees of a function or class method:

```bash
python -m src.code_graph --callees _child_env
python -m src.code_graph --callees src.workload_run:_child_env --root .
```

Build the full deterministic index (writes `.frankenbrain/code_graph.json` by default):

```bash
python -m src.code_graph --root . --no-telemetry
```

Both query flags print sorted JSON to stdout and do not modify `code_graph.json`.

## Scope and Limits

- Direct static calls only:
  - Same-module `func()`.
  - Imported module calls `module.func()` or `alias.func()` resolving to a repo module.
  - Imported symbol calls `from x import func; func()` (including aliases).
- Only direct, statically resolvable calls are extracted. Known misses: calls
  inside decorator expressions and default arguments, relative imports inside
  `__init__.py`, and dynamic/attribute calls (`self.x()`, `obj.m()`,
  `getattr(...)()`). External stdlib/third-party calls are also skipped, so
  extracted edges carry no speculation about those calls.
- Never install external graph packages into `.venv`; use this stdlib bridge.

## Pointers

- Bridge implementation: `src/code_graph.py`
- Contract tests: `tests/test_code_graph.py`
- Spec: `[[spec-knowledge-graph]]`
