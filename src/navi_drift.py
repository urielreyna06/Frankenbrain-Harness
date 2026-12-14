"""N3 -- read-only drift diagnostics (NaVi-Drift).

Read-only, deterministic, no-LLM diagnostics over a ``graph.json`` produced by
``vault_graph`` (N1), composing N1 + ``navi_query`` + ``vault_links``. Reports
a typed list of findings; never corrects anything.

Contract locked by ``tests/test_navi_drift.py`` (decision-log 2026-08-11):

- Emitted diagnostics: ``broken_edge`` (m == 0, ERROR), ``ambiguous_edge``
  (m >= 2, WARNING, sorted candidates), ``target_resolves_outside_node_set``
  (m == 1 and the only match lives in a dot-directory, INFO), ``stale_pointer``
  (severity depends on evidence -- see below), ``count_drift`` (ERROR),
  ``orphan`` (INFO).
- ``stale_pointer`` composes ``vault_links.checkpoint_ordering`` (not the
  older ``vault_links.stale_pointer``, kept unchanged for its own callers),
  a confidence-graded check: git creation history determines the order ->
  ERROR; only mtime or filename order determines it -> WARNING, never ERROR;
  no evidence or an exact timestamp tie -> INFO (``ordering_source:
  "unverifiable"``). Filename-only ordering was silently wrong for 7 of 9
  same-day checkpoint groups measured in the real vault (decision-log
  2026-08-15, Ronda 13) -- git is required for ERROR precisely because that
  is the only source immune to both the clone-mtime and same-day-filename
  failure modes. The finding always carries ``ordering_source``/
  ``confidence``/``reason`` alongside the original ``pointed``/``newer``.
- ``unresolved_target`` is a *derived* property (broken OR ambiguous), exposed
  only as ``summary.unresolved_targets``; never a classification or finding.
- The four edge categories are mutually exclusive and exhaustive:
  ``resolved + outside_node_set + broken + ambiguous == len(edges)``, computed
  against the full current ``load_notes`` universe (dot-dirs included as
  targets). An m == 1 non-dot target outside graph.json's node set is
  ``resolved``; ``count_drift`` reports the missing node.
- ``count_drift`` re-measures with N1's filters (``vault_graph.build_graph``);
  broken/ambiguous edges still count as extracted edges. Each difference is
  ``{counter: {"graph": X, "measured": Y}}``; only discrepant counters appear.
- ``orphan`` is computed from graph.json alone: a node with no outgoing edge
  (any ``from``) and no incoming edge (non-null ``to``). An edge with
  ``to: null`` still gives its ``from`` node an outgoing edge.
- CLI exit codes: 0 = no ERROR/WARNING; 1 = at least one ERROR/WARNING;
  2 = vault/environment error (missing vault, invalid ``--out``, write error);
  3 = graph.json missing; 4 = graph.json invalid; 5 = schema invalid (the last
  three via ``navi_query.load_graph``); 10 = graph.json is *stale* per the
  freshness gate (``src/graph_freshness.py``, checked before ``load_graph``) --
  empty stdout, stderr explains the cause, no partial drift report is ever
  produced. Missing/corrupt graphs continue to surface as 3/4/5 above,
  unchanged; the gate only adds a rejection for the one state that previously
  had none: a graph that parses but no longer matches the vault (stale mtime
  or node-count drift against ``vault_graph.node_ids``).
- ``--out`` writes the same bytes as stdout, atomically, overwriting
  unconditionally, without creating parent directories. The canonical taxonomy
  folders and the protected names ``graph.json`` / ``session-pack.md`` /
  ``decision-log.md`` are rejected anywhere (exit 2); nothing is ever written
  into canonical memory.

Spec: vault ``10_Specs/spec-knowledge-graph.md`` (N3 row).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    from src._vault import atomic_write_text, load_notes
    from src.graph_freshness import check_freshness
    from src.navi_query import GraphQueryError, load_graph
    from src.vault_graph import build_graph
    from src.vault_links import checkpoint_ordering
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import atomic_write_text, load_notes  # type: ignore[no-redef]
    from graph_freshness import check_freshness  # type: ignore[no-redef]
    from navi_query import GraphQueryError, load_graph  # type: ignore[no-redef]
    from vault_graph import build_graph  # type: ignore[no-redef]
    from vault_links import checkpoint_ordering  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

#: The five counters ``count_drift`` compares, in stable report order.
_COUNTERS = ("schema_version", "nodes", "edges", "edges_extracted", "edges_inferred")

#: Canonical taxonomy folders: never a valid ``--out`` destination.
_CANONICAL_FOLDERS = ("00_System", "10_Specs", "20_Checkpoints", "30_Skills")

#: Protected names: never a valid ``--out`` destination, in any location.
_PROTECTED_NAMES = ("graph.json", "session-pack.md", "decision-log.md")

#: Exit code when the freshness gate (``src/graph_freshness.py``) rejects a
#: *stale* graph.json before any drift report is produced -- empty stdout, a
#: stderr explanation, no partial report. ``missing``/``corrupt`` graphs were
#: already rejected before this gate existed, via ``load_graph`` raising
#: ``GraphQueryError`` below (exit 3/4/5, contract locked by this module's
#: tests since 2026-08-11) -- that path is unchanged and takes precedence for
#: those two states, so this code is reserved for the failure mode that had
#: no rejection at all before: a graph that parses but no longer matches the
#: vault it claims to describe.
GRAPH_STALE_EXIT_CODE = 10


# --- Pure core ----------------------------------------------------------------


def _in_dot_directory(relpath: str) -> bool:
    """True when the note lives in a dot-directory (mirrors ``vault_links``)."""
    return any(part.startswith(".") for part in Path(relpath).parts[:-1])


def _stem_index(notes: dict[str, str]) -> dict[str, list[str]]:
    """Build a ``{stem: [relpath, ...]}`` index from notes.

    T08 (TD03): one O(N) pass replaces the O(E x N) scan that previously
    happened inside ``classify_edge`` for every edge.
    """
    index: dict[str, list[str]] = {}
    for rel in notes:
        index.setdefault(Path(rel).stem, []).append(rel)
    return index


def _classify_edge_with_index(edge: dict, index: dict[str, list[str]]) -> dict:
    """Classify one edge against a precomputed stem index.

    O(K log K) where K is the number of matching paths (usually 0 or 1).
    """
    matches = sorted(index.get(edge["target"], []))
    m = len(matches)
    if m == 0:
        return {"classification": "broken", "m": 0, "candidates": []}
    if m >= 2:
        return {"classification": "ambiguous", "m": m, "candidates": matches}
    if _in_dot_directory(matches[0]):
        return {"classification": "outside_node_set", "m": 1, "candidates": []}
    return {"classification": "resolved", "m": 1, "candidates": []}


def classify_edge(edge: dict, notes: dict[str, str]) -> dict:
    """Classify one graph edge against the current note universe.

    m counts current notes whose stem equals ``edge["target"]`` (dot-dir notes
    included). Returns ``{"classification", "m", "candidates"}`` with
    classification one of ``resolved`` / ``outside_node_set`` / ``broken`` /
    ``ambiguous``. Never ``unresolved_target``.
    """
    return _classify_edge_with_index(edge, _stem_index(notes))


def _classify_edges(graph: dict, index: dict[str, list[str]]) -> list[dict]:
    """Classify all edges using a precomputed stem index. T08 (TD03)."""
    return [_classify_edge_with_index(edge, index) for edge in graph["edges"]]


def _findings_from_classifications(
    graph: dict, classifications: list[dict]
) -> list[dict]:
    """Emit edge findings from precomputed classifications. T08 (TD03).

    Resolved edges are silent. Deterministic: graph edge order is stable.
    """
    _BY_CLASSIFICATION = {
        "broken": ("broken_edge", "ERROR"),
        "ambiguous": ("ambiguous_edge", "WARNING"),
        "outside_node_set": ("target_resolves_outside_node_set", "INFO"),
    }
    findings: list[dict] = []
    for edge, cls in zip(graph["edges"], classifications):
        if cls["classification"] == "resolved":
            continue
        diagnostic, severity = _BY_CLASSIFICATION[cls["classification"]]
        findings.append(
            {
                "diagnostic": diagnostic,
                "classification": cls["classification"],
                "severity": severity,
                "source": "graph.json",
                "edge_key": f"{edge['from']} -> {edge['target']} ({edge['kind']})",
                "from": edge["from"],
                "target": edge["target"],
                "kind": edge["kind"],
                "m": cls["m"],
                "candidates": cls["candidates"],
            }
        )
    return findings


def diagnose_edges(graph: dict, notes: dict[str, str]) -> list[dict]:
    """Emit edge findings (broken / ambiguous / outside-node-set); resolved
    edges are silent. Deterministic: graph edge order is stable."""
    return _findings_from_classifications(
        graph, _classify_edges(graph, _stem_index(notes))
    )


def _counters_from_graph(graph: dict) -> dict:
    """The five N1 counters as a flat map (graph.json side)."""
    return {
        "schema_version": graph["schema_version"],
        "nodes": graph["summary"]["nodes"],
        "edges": graph["summary"]["edges"],
        "edges_extracted": graph["summary"]["edges_extracted"],
        "edges_inferred": graph["summary"]["edges_inferred"],
    }


def _measure(notes: dict[str, str]) -> dict:
    """Deterministic re-measurement with N1's filters."""
    return _counters_from_graph(build_graph(notes))


def _count_drift(graph: dict, measured_counts: dict) -> dict:
    """Return ``{counter: {"graph": X, "measured": Y}}`` for every discrepant
    counter against a precomputed re-measurement. Empty when the graph matches
    a fresh re-measurement. T08 (TD03): the caller measures once and reuses it."""
    graph_counts = _counters_from_graph(graph)
    differences: dict[str, dict] = {}
    for key in _COUNTERS:
        graph_value = graph_counts[key]
        measured_value = measured_counts[key]
        if graph_value != measured_value:
            differences[key] = {"graph": graph_value, "measured": measured_value}
    return differences


def count_drift(graph: dict, notes: dict[str, str]) -> dict:
    """Return ``{counter: {"graph": X, "measured": Y}}`` for every discrepant
    counter. Empty when the graph matches a fresh re-measurement."""
    return _count_drift(graph, _measure(notes))


def detect_orphans(graph: dict) -> list[str]:
    """Sorted graph.json node ids with neither incoming nor outgoing edges.

    Computed from graph.json alone: a resolved target contributes to incoming;
    any edge (including one with ``to: null``) contributes its ``from`` to
    outgoing.
    """
    outgoing = {edge["from"] for edge in graph["edges"]}
    incoming = {edge["to"] for edge in graph["edges"] if edge["to"] is not None}
    return sorted(
        node["id"]
        for node in graph["nodes"]
        if node["id"] not in outgoing and node["id"] not in incoming
    )


def report(vault: str | Path, graph: dict) -> dict:
    """Full drift report: ``{"findings": [...], "summary": {...}}``.

    Pure against the inputs: reads the vault only through ``load_notes`` /
    ``checkpoint_ordering``, never writes, never prints, no timestamps.
    """
    vault = Path(vault)
    notes = load_notes(vault)

    index = _stem_index(notes)
    classifications = _classify_edges(graph, index)
    findings: list[dict] = _findings_from_classifications(graph, classifications)

    ordering = checkpoint_ordering(vault)
    if ordering.pointed is not None and (ordering.newer or ordering.is_stale is None):
        if ordering.ordering_source == "git":
            severity = "ERROR"
        elif ordering.is_stale is None:
            severity = "INFO"
        else:
            severity = "WARNING"
        findings.append(
            {
                "diagnostic": "stale_pointer",
                "classification": "stale_pointer",
                "severity": severity,
                "source": "vault",
                "pointed": ordering.pointed,
                "newer": ordering.newer,
                "ordering_source": ordering.ordering_source,
                "confidence": ordering.confidence,
                "reason": ordering.reason,
            }
        )

    measured = _measure(notes)
    differences = _count_drift(graph, measured)
    if differences:
        findings.append(
            {
                "diagnostic": "count_drift",
                "classification": "count_drift",
                "severity": "ERROR",
                "source": "graph.json",
                "graph": _counters_from_graph(graph),
                "measured": measured,
                "differences": differences,
            }
        )

    for node in detect_orphans(graph):
        findings.append(
            {
                "diagnostic": "orphan",
                "classification": "orphan",
                "severity": "INFO",
                "source": "graph.json",
                "node": node,
            }
        )

    broken = sum(1 for c in classifications if c["classification"] == "broken")
    ambiguous = sum(1 for c in classifications if c["classification"] == "ambiguous")
    summary = {
        "edges_classified": len(graph["edges"]),
        "resolved": sum(
            1 for c in classifications if c["classification"] == "resolved"
        ),
        "outside_node_set": sum(
            1 for c in classifications if c["classification"] == "outside_node_set"
        ),
        "broken": broken,
        "ambiguous": ambiguous,
        "unresolved_targets": broken + ambiguous,
        "total_findings": len(findings),
        "errors": sum(1 for f in findings if f["severity"] == "ERROR"),
        "warnings": sum(1 for f in findings if f["severity"] == "WARNING"),
        "informational": sum(1 for f in findings if f["severity"] == "INFO"),
    }
    return {"findings": findings, "summary": summary}


# --- CLI / I/O ----------------------------------------------------------------


def _reject_out(path: Path) -> bool:
    """True when *path* may not be written to (canonical memory or a protected
    name). Kept conservative: canonical folder segments are rejected anywhere."""
    if path.name in _PROTECTED_NAMES:
        return True
    if any(part in _CANONICAL_FOLDERS for part in path.parts):
        return True
    return False


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Report drift between graph.json and the vault (N3). Read-only."
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root directory. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    parser.add_argument(
        "--graph",
        type=Path,
        default=None,
        help="Path to graph.json (default: <vault>/.frankenbrain/graph.json).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Mirror the report to this derived path (default: stdout only).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    vault = resolve_vault_arg(args.vault)
    if not vault.is_dir():
        print(f"Error: vault directory does not exist: {vault}", file=sys.stderr)
        return 2

    out = Path(args.out) if args.out is not None else None
    if out is not None and _reject_out(out):
        print(f"Error: invalid --out path: {out}", file=sys.stderr)
        return 2

    graph_path = (
        Path(args.graph)
        if args.graph is not None
        else vault / ".frankenbrain" / "graph.json"
    )

    freshness = check_freshness(vault, graph_path)
    if freshness.status == "stale":
        print(f"Error: graph.json is stale: {freshness.reason}", file=sys.stderr)
        return GRAPH_STALE_EXIT_CODE

    try:
        graph = load_graph(graph_path)
    except GraphQueryError as exc:
        print(f"Error ({exc.code}): {exc.message}", file=sys.stderr)
        return exc.exit_code

    result = report(vault, graph)
    text = json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    if out is not None:
        try:
            atomic_write_text(out, text)
        except OSError as exc:
            print(f"Error: cannot write {out}: {exc}", file=sys.stderr)
            return 2

    sys.stdout.write(text)
    summary = result["summary"]
    return 1 if (summary["errors"] + summary["warnings"]) > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
