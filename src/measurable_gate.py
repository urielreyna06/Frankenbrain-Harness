"""Minimal "measurable" gate for skill_router and vault_graph (harvest IP-1).

A check is only green if it can be shown to fail. Each gate runs a known-valid
fixture (must pass) and a known-invalid fixture (must fail) before it looks at
the real corpus. An empty corpus is NO_MEDIBLE, never PASS.

Exit code: 0 only when every gate is PASS; 1 on any FAIL; 2 when nothing failed
but some gate is NO_MEDIBLE. The printed statuses and the code come from the
same result list.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

try:
    from src._vault import load_notes
    from src.skill_router import (
        NO_MATCH,
        SkillRecord,
        load_skill_catalog,
        route_skills,
        tokenize,
    )
    from src.vault_graph import build_graph
    from src.vault_resolve import resolve_vault_arg
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import load_notes  # type: ignore[no-redef]
    from skill_router import (  # type: ignore[no-redef]
        NO_MATCH,
        SkillRecord,
        load_skill_catalog,
        route_skills,
        tokenize,
    )
    from vault_graph import build_graph  # type: ignore[no-redef]
    from vault_resolve import resolve_vault_arg  # type: ignore[no-redef]

PASS = "PASS"
FAIL = "FAIL"
NO_MEDIBLE = "NO_MEDIBLE"


@dataclass(frozen=True)
class GateResult:
    name: str
    status: str
    detail: str = ""


def run_gate(
    name: str,
    corpus: Sequence,
    probe: Callable[[object], bool],
    valid: object,
    invalid: object,
) -> GateResult:
    """Falsifier first, then the corpus. Empty corpus is NO_MEDIBLE."""
    if not probe(valid):
        return GateResult(name, FAIL, "falsifier broken: valid fixture did not pass")
    if probe(invalid):
        return GateResult(name, FAIL, "falsifier broken: invalid fixture passed")
    if not corpus:
        return GateResult(name, NO_MEDIBLE, "empty corpus, nothing measured")
    bad = [item for item in corpus if not probe(item)]
    if bad:
        return GateResult(name, FAIL, f"{len(bad)} of {len(corpus)} failed")
    return GateResult(name, PASS, f"{len(corpus)} measured")


def _record(name: str, description: str) -> SkillRecord:
    return SkillRecord(
        name=name,
        description=description,
        name_tokens=tuple(tokenize(name)),
        desc_tokens=tuple(tokenize(description)),
    )


def _skill_routable(item: object) -> bool:
    """A skill is routable if the router can score it against its own text."""
    assert isinstance(item, SkillRecord)
    result = route_skills(item.description, [item])
    return result.decision != NO_MATCH or bool(result.candidates)


def _edge_resolves(item: object) -> bool:
    assert isinstance(item, dict)
    return item.get("to") is not None


def skill_router_gate(vault: Path) -> GateResult:
    return run_gate(
        "skill_router",
        load_skill_catalog(vault),
        _skill_routable,
        _record("pdf-forms", "fill pdf forms and extract pdf text"),
        _record("pdf-forms", ""),
    )


def vault_graph_gate(vault: Path) -> GateResult:
    edges = build_graph(load_notes(vault))["edges"] if vault.is_dir() else []
    return run_gate("vault_graph", edges, _edge_resolves, {"to": "a.md"}, {"to": None})


def run_gates(vault: Path) -> list[GateResult]:
    return [skill_router_gate(vault), vault_graph_gate(vault)]


def exit_code(results: Sequence[GateResult]) -> int:
    if any(r.status == FAIL for r in results):
        return 1
    if any(r.status == NO_MEDIBLE for r in results):
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measurable gate (harvest IP-1).")
    parser.add_argument("--vault", type=Path, default=None)
    args = parser.parse_args(argv)
    results = run_gates(resolve_vault_arg(args.vault))
    for r in results:
        print(f"{r.name:<14} {r.status}  {r.detail}")
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main())
