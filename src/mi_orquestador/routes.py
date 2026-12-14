"""Task kind -> model routing, free tier only.

This module is deliberately pure: it imports nothing from ``client`` and makes
no network call, so the routing decisions stay testable without an API key.

Since 2026-08-30 the project runs on ``:free`` models exclusively. That choice
drives two things that a paid table would not need:

* **Chains, not ids.** Free variants are withdrawn without notice. Each route
  carries an ordered list; ``client`` hands the whole list to OpenRouter, whose
  ``models`` parameter fails over natively.
* **Long timeouts.** Free endpoints are queued behind paying traffic, so they
  need more headroom than a paid model would, not less.

The table's justification and the date the catalogue was consulted live in the
vault at ``10_Specs/arquitectura/modelos-y-tareas.md``. Change one, change both.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Mapping


class TaskKind(Enum):
    """What the caller is asking for, not which model answers it."""

    PLANIFICACION = "planificacion"
    CODIGO = "codigo"
    REVISION = "revision"
    RESUMEN = "resumen"


@dataclass(frozen=True)
class Route:
    """A preference-ordered model chain plus the limits for one kind of task."""

    models: tuple[str, ...]
    timeout_s: float
    max_output_tokens: int

    @property
    def model(self) -> str:
        """The first choice."""
        return self.models[0]

    @property
    def fallbacks(self) -> tuple[str, ...]:
        """Everything after the first choice, in order."""
        return self.models[1:]


#: Re-chosen against the live OpenRouter catalogue on 2026-12-04, filtered to the
#: 12 ``:free`` variants then available (the 2026-08-30 roster had lost 8 of its
#: 12 ids). Free rosters churn: re-verify with
#: ``curl -s https://openrouter.ai/api/v1/models`` when a route starts 404ing.
ROUTES: Mapping[TaskKind, Route] = MappingProxyType(
    {
        # Largest reasoning model on the free roster (550B, 1M context).
        TaskKind.PLANIFICACION: Route(
            models=(
                "nvidia/nemotron-3-ultra-550b-a55b:free",
                "nvidia/nemotron-3.5-super-vl:free",
                "google/gemma-4-31b-it:free",
            ),
            timeout_s=300.0,
            max_output_tokens=8000,
        ),
        # Code-specialised head first (agentic coding model); then generalists.
        TaskKind.CODIGO: Route(
            models=(
                "particle-ai/particle-1:free",
                "nvidia/nemotron-3.5-super-vl:free",
                "google/gemma-4-31b-it:free",
            ),
            timeout_s=300.0,
            max_output_tokens=16000,
        ),
        # A different vendor than PLANIFICACION on purpose: a reviewer that
        # shares the writer's reasoning lineage is a weaker reviewer.
        TaskKind.REVISION: Route(
            models=(
                "baidu/ernie-5.5-flash-preview:free",
                "google/gemma-4-31b-it:free",
                "recursive/flint-v1.1:free",
            ),
            timeout_s=300.0,
            max_output_tokens=8000,
        ),
        # High volume, low value per call: the fastest heads, smallest ceiling.
        TaskKind.RESUMEN: Route(
            models=(
                "nvidia/nemotron-3.5-lightning:free",
                "liquid/lfm-3-1.7b:free",
                "google/gemma-4-26b-a4b-it:free",
            ),
            timeout_s=120.0,
            max_output_tokens=2000,
        ),
    }
)


def route_for(kind: TaskKind) -> Route:
    """Return the :class:`Route` for *kind*.

    Raises ``TypeError`` on anything that is not a :class:`TaskKind` -- a bare
    string that happens to match an enum value must not silently route, because
    a typo would then pick a model rather than fail.
    """
    if not isinstance(kind, TaskKind):
        raise TypeError(f"expected TaskKind, got {type(kind).__name__}")
    return ROUTES[kind]
