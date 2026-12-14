"""Graph freshness gate -- refuse to trust a missing/corrupt/stale graph.json.

Read-only precondition check, inserted by ``navi_drift`` before it loads
``graph.json``, so a frozen snapshot is never audited as if it were current
(the exact gap ``20_Checkpoints/2026-08-15_graph-refresh-pre-batch.md``
documents: a 134-node graph silently auditing a 151-note vault for the whole
supervised pilot).

Contract:

- ``check_freshness(vault, graph_path) -> FreshnessResult`` classifies the
  graph into exactly one of four states: ``fresh`` / ``stale`` / ``missing`` /
  ``corrupt``. Pure classifier over read-only inputs -- it never writes to
  ``graph.json``, to any note, or anywhere else.
- ``missing``: the graph path does not exist, or cannot be read (I/O error).
  Reuses ``navi_query.load_graph``'s own missing/read-error handling rather
  than re-deriving it.
- ``corrupt``: the graph is not valid JSON, does not match the N1 schema
  (``navi_query.validate_schema``), or freshness could not be measured with
  sufficient evidence -- e.g. the vault has no notes to compare against, or a
  note could not be stat'd. Never ``fresh`` in any of these cases.
- ``stale``: at least one vault note -- *every* note, including dot-directory
  ones, since those are valid edge targets in ``vault_graph`` and a change
  there can change edge resolution -- has an mtime newer than ``graph.json``,
  or the graph's node count does not match a fresh count of eligible nodes
  (``vault_graph.node_ids``, the same dot-directory exclusion N1 uses; this
  module never re-derives that filter).
- ``fresh`` only when the graph parsed *and* both the mtime and node-count
  measurements completed *and* both agree with the vault's current state.
  Incomplete measurement never yields ``fresh``.

Spec: vault ``10_Specs/spec-knowledge-graph.md`` (N1/N3 rows).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

try:
    from src._vault import load_notes
    from src.navi_query import (
        GraphMissingError,
        JsonInvalidError,
        SchemaInvalidError,
        load_graph,
    )
    from src.vault_graph import node_ids
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import load_notes  # type: ignore[no-redef]
    from navi_query import (  # type: ignore[no-redef]
        GraphMissingError,
        JsonInvalidError,
        SchemaInvalidError,
        load_graph,
    )
    from vault_graph import node_ids  # type: ignore[no-redef]


@dataclass(frozen=True)
class FreshnessResult:
    """One freshness verdict: ``status`` plus a human-readable ``reason``.

    ``notes_measured`` / ``graph_node_count`` / ``measured_node_count`` are
    additive coverage fields (T09/M05): they report the observed universe so a
    caller can publish *what* a ``fresh`` verdict was measured against. They
    are ``None`` when the corresponding measurement never completed.
    """

    status: str  # "fresh" | "stale" | "missing" | "corrupt"
    reason: str
    notes_measured: int | None = None
    graph_node_count: int | None = None
    measured_node_count: int | None = None


def check_freshness(vault: str | Path, graph_path: str | Path) -> FreshnessResult:
    """Classify *graph_path*'s freshness against *vault*. Read-only.

    Never returns ``fresh`` unless mtime and node-count measurements both
    completed successfully and both agree with the vault's current state.
    """
    vault = Path(vault)
    graph_path = Path(graph_path)

    try:
        graph = load_graph(graph_path)
    except GraphMissingError as exc:
        return FreshnessResult("missing", str(exc))
    except (JsonInvalidError, SchemaInvalidError) as exc:
        return FreshnessResult("corrupt", str(exc))

    try:
        graph_mtime = graph_path.stat().st_mtime
    except OSError as exc:
        return FreshnessResult("corrupt", f"cannot stat graph file: {exc}")

    notes = load_notes(vault)
    if not notes:
        return FreshnessResult(
            "corrupt", "vault has no notes to measure freshness against"
        )
    notes_measured = len(notes)

    for relpath in notes:
        try:
            note_mtime = (vault / relpath).stat().st_mtime
        except OSError as exc:
            return FreshnessResult("corrupt", f"cannot stat note {relpath}: {exc}")
        if note_mtime > graph_mtime:
            return FreshnessResult("stale", f"note newer than graph.json: {relpath}")

    graph_node_count = len(graph.get("nodes", []))
    measured_node_count = len(node_ids(notes))
    if graph_node_count != measured_node_count:
        return FreshnessResult(
            "stale",
            "node count mismatch: graph="
            f"{graph_node_count} measured={measured_node_count}",
            notes_measured=notes_measured,
            graph_node_count=graph_node_count,
            measured_node_count=measured_node_count,
        )

    return FreshnessResult(
        "fresh",
        "graph.json mtime and node count match the vault",
        notes_measured=notes_measured,
        graph_node_count=graph_node_count,
        measured_node_count=measured_node_count,
    )
