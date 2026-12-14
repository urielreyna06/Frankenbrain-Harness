"""N1 -- deterministic initial knowledge-graph index of the vault.

Read-only bridge. Loads every ``.md`` note under a vault root and emits a
deterministic ``graph.json`` (derived, reconstructible artifact -- spec
``10_Specs/spec-knowledge-graph.md``, N1 row).

Contract locked by ``tests/test_vault_graph.py``:

- Nodes are vault-relative POSIX paths; identity is the relpath. Notes in
  dot-directories are *targets only*, never nodes (mirrors ``vault_links``).
- Every edge carries ``provenance: "EXTRACTED"``. There is no inferred pass in
  N1, so ``edges_inferred`` is always 0 by construction.
- Wikilinks/embeds resolve by filename stem against *all* loaded notes
  (dot-dir notes included). ``to`` is ``None`` when the target is missing or
  ambiguous (multiple stems match); the edge is still ``EXTRACTED``.
- ``graph.json`` is byte-deterministic: sorted nodes/edges, sorted keys, no
  timestamps, ``ensure_ascii=False``. Indexing twice yields identical bytes.

Composes existing bridges rather than re-parsing the same formats:
``_vault.load_notes``, ``vault_links.extract_links``/``strip_code``, and
``vault_search`` frontmatter helpers. Telemetry uses the canonical envelope
from ``telemetry`` (``graph_index_started`` / ``graph_index_finished``).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

try:
    from src._vault import load_notes
    from src.vault_links import extract_links, strip_code
    from src.vault_resolve import resolve_vault_arg
    from src.frontmatter import parse_frontmatter as parse_fm
    from src.vault_search import parse_tags
    from src.telemetry import emit_event
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import load_notes  # type: ignore[no-redef]
    from vault_links import extract_links, strip_code  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]
    from frontmatter import parse_frontmatter as parse_fm  # type: ignore[no-redef]
    from vault_search import parse_tags  # type: ignore[no-redef]
    from telemetry import emit_event  # type: ignore[no-redef]

SCHEMA_VERSION = 1

#: Budget: nodes above this abort the index with an explicit error (spec SS9:
#: "grafo que crece sin cota"). Generous for Fase 1; explicit rather than silent.
MAX_NODES = 100_000

_EMBED = re.compile(r"!\[\[([^\[\]]+?)\]\]")


def _in_dot_directory(relpath: str) -> bool:
    """True when the note lives in a dot-directory (mirrors ``vault_links``)."""
    return any(part.startswith(".") for part in Path(relpath).parts[:-1])


def parse_frontmatter(content: str) -> dict[str, str | list[str]]:
    """Return ``{title, type, tags}`` from a note's leading YAML frontmatter.

    ``title`` and ``type`` are the scalar values of those keys (or ``None``);
    ``tags`` reuse ``vault_search.parse_tags`` (inline ``[a, b]`` and block
    ``- a`` forms). A note without frontmatter yields all-``None``/empty.
    """
    result: dict[str, str | list[str]] = {"title": None, "type": None, "tags": []}
    data, _ = parse_fm(content, raw=True)
    for key in ("title", "type"):
        value = data.get(key, "").strip("\"'")
        if value:
            result[key] = value
    result["tags"] = parse_tags(content)
    return result


def extract_embeds(text: str) -> list[str]:
    """Return ``![[target]]`` embed targets in order, deduplicated.

    Applies the same code-block/code-span stripping and ``|alias`` /
    ``#heading`` / ``^block-ref`` normalization as ``vault_links.extract_links``
    so the two edge kinds share one resolution rule.
    """
    seen: set[str] = set()
    targets: list[str] = []
    for raw in _EMBED.findall(strip_code(text)):
        target = raw.split("|", 1)[0].split("#", 1)[0].split("^", 1)[0].strip()
        if target and target not in seen:
            seen.add(target)
            targets.append(target)
    return targets


def node_ids(notes: dict[str, str]) -> list[str]:
    """Vault-relative paths eligible as graph nodes, sorted.

    Notes in dot-directories are excluded (mirrors ``vault_links``): they are
    valid edge *targets* but never nodes. Shared with ``graph_freshness`` so
    node counting never re-derives this filter independently.
    """
    return sorted(rel for rel in notes if not _in_dot_directory(rel))


def build_graph(notes: dict[str, str]) -> dict:
    """Turn ``{relpath: content}`` into the deterministic graph document.

    Pure function: no I/O, no timestamps, stable node/edge order, every edge
    ``EXTRACTED``. Resolution universe is *all* loaded notes (dot-dir notes are
    valid targets); a stem matching zero or several notes yields ``to: None``.
    """
    stems: dict[str, list[str]] = {}
    for rel in sorted(notes):
        stems.setdefault(Path(rel).stem, []).append(rel)

    nodes: list[dict] = []
    edges: list[dict] = []
    for rel in node_ids(notes):
        fm = parse_frontmatter(notes[rel])
        nodes.append(
            {
                "id": rel,
                "stem": Path(rel).stem,
                "title": fm["title"],
                "type": fm["type"],
                "tags": fm["tags"],
            }
        )
        outgoing = [(t, "wikilink") for t in extract_links(notes[rel])] + [
            (t, "embed") for t in extract_embeds(notes[rel])
        ]
        for target, kind in outgoing:
            matches = stems.get(target, [])
            edges.append(
                {
                    "from": rel,
                    "to": matches[0] if len(matches) == 1 else None,
                    "target": target,
                    "kind": kind,
                    "provenance": "EXTRACTED",
                }
            )

    edges.sort(key=lambda e: (e["from"], e["to"] or "", e["kind"], e["target"]))
    return {
        "schema_version": SCHEMA_VERSION,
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
        raise ValueError(f"vault root does not exist: {root}")
    if not root.is_dir():
        raise ValueError(f"vault root is not a directory: {root}")


def index_vault(
    vault: str | Path,
    *,
    out: str | Path | None = None,
    telemetry: str | Path | None = None,
    max_nodes: int = MAX_NODES,
) -> dict:
    """Index *vault*, write ``graph.json``, and return the graph document.

    *out* defaults to ``<vault>/.frankenbrain/graph.json`` (spec SS3: derived
    artifacts live in ``.frankenbrain/``, outside the canonical taxonomy).
    *telemetry* enables the canonical ``graph_index_started`` /
    ``graph_index_finished`` events; ``None`` disables telemetry entirely.

    Raises:
        ValueError: the vault root is missing/not a directory, or *max_nodes*
            is exceeded.
    """
    root = Path(vault)
    _require_usable_root(root)

    if telemetry is not None:
        emit_event(
            Path(telemetry),
            "graph_index_started",
            runtime="local-cli",
            agent="vault-graph",
            model="n/a",
        )

    started = time.perf_counter()
    try:
        notes = load_notes(root)
        if len(notes) > max_nodes:
            raise ValueError(
                f"index budget exceeded: {len(notes)} notes > {max_nodes} (--max-nodes)"
            )
        graph = build_graph(notes)
    except BaseException:
        if telemetry is not None:
            emit_event(
                Path(telemetry),
                "graph_index_finished",
                payload={"error": "index_failed"},
                result_status="failed",
                runtime="local-cli",
                agent="vault-graph",
                model="n/a",
            )
        raise
    duration_ms = int((time.perf_counter() - started) * 1000)

    out_path = Path(out) if out is not None else root / ".frankenbrain" / "graph.json"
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
            agent="vault-graph",
            model="n/a",
        )
    return graph


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Index the vault into a deterministic graph.json (N1)."
    )
    parser.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root directory. Default: VAULT_ROOT, then the workspace descriptor.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output path for graph.json (default: <vault>/.frankenbrain/graph.json).",
    )
    parser.add_argument(
        "--telemetry",
        type=Path,
        default=None,
        help="JSONL path for graph_index events (default: "
        "<vault>/.frankenbrain/telemetry.jsonl).",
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

    vault = resolve_vault_arg(args.vault)
    telemetry: Path | None = None
    if not args.no_telemetry:
        telemetry = args.telemetry or vault / ".frankenbrain" / "telemetry.jsonl"

    try:
        graph = index_vault(
            vault,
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
