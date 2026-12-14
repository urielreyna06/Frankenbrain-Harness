"""Orchestration layer between the vault and OpenRouter.

Layer 2 of the architecture in ``10_Specs/arquitectura/``: the vault is the
memory, this package picks and calls the brain, and OpenRouter supplies it.

Hard constraint, not a convention: **nothing in this package writes the vault.**
It returns text. Every vault write keeps going through the tested bridges in
``src/``, so the vault retains exactly one authoritative writer (SOUL P3).
"""

from __future__ import annotations

__all__ = ["TaskKind", "Route", "route_for"]

try:  # pragma: no cover - import shim matching the rest of ``src``
    from src.mi_orquestador.routes import Route, TaskKind, route_for
except ImportError:  # pragma: no cover
    from mi_orquestador.routes import (  # type: ignore[no-redef]
        Route,
        TaskKind,
        route_for,
    )
