"""Per-call session telemetry for the OpenRouter path.

This module opens **no new log**. It emits into the canonical U4 envelope via
:mod:`src.telemetry`, the same file ``ollama_bridge`` writes and
``usage_report`` reads, so everything already built on that log keeps working
and the two runtimes stay comparable. ``actor.runtime`` is what tells them
apart.

Writing telemetry is not a vault-note write: notes keep going through the
bridges, and telemetry keeps going through ``telemetry.py``. One authoritative
writer per concern (SOUL P3) is preserved either way.

The load-bearing field is ``served_model`` recorded next to ``requested_model``.
Routes are fallback chains, so the model that answers is often not the model
that was asked for -- and the gap between them is the only signal that says
which chain heads are actually reachable. That is the raw material for
reordering the chains from data rather than intuition.
"""

from __future__ import annotations

import uuid
from pathlib import Path

try:  # pragma: no cover - import shim matching the rest of ``src``
    from src import telemetry
    from src._vault import DEFAULT_VAULT
    from src.mi_orquestador.routes import TaskKind, route_for
    from src.workspace import resolve_default_telemetry_path
except ImportError:  # pragma: no cover
    import telemetry  # type: ignore[no-redef]
    from _vault import DEFAULT_VAULT  # type: ignore[no-redef]
    from mi_orquestador.routes import TaskKind, route_for  # type: ignore[no-redef]

#: Same log ``ollama_bridge`` writes. Shared on purpose. Single configured
#: destination (M06/TD14): the workspace descriptor's ``defaults.telemetry.path``
#: resolved against the vault, falling back to the historical path.
DEFAULT_LOG_PATH, _ = resolve_default_telemetry_path()

#: Distinguishes these events from the Ollama loop's inside one log.
RUNTIME = "mi_orquestador"


def _is_free(model: str) -> bool:
    return model.endswith(":free")


class SessionRecorder:
    """Records one session's model calls into the canonical telemetry log."""

    def __init__(
        self,
        log_path: Path | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
    ) -> None:
        self.log_path = Path(log_path) if log_path else DEFAULT_LOG_PATH
        self.session_id = session_id or "ses_" + uuid.uuid4().hex[:12]
        self.run_id = run_id or "run_" + uuid.uuid4().hex[:12]
        self._calls = 0
        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._fallbacks = 0

    # --- helpers ---------------------------------------------------------

    @staticmethod
    def _require_kind(kind: TaskKind) -> TaskKind:
        if not isinstance(kind, TaskKind):
            raise TypeError(f"expected TaskKind, got {type(kind).__name__}")
        return kind

    def _emit(
        self,
        event_type: str,
        payload: dict,
        *,
        model: str | None = None,
        result_status: str = "success",
    ) -> dict:
        return telemetry.emit_event(
            self.log_path,
            event_type,
            payload=payload,
            result_status=result_status,
            session_id=self.session_id,
            run_id=self.run_id,
            runtime=RUNTIME,
            model=model,
        )

    # --- recording -------------------------------------------------------

    def record_request(self, kind: TaskKind) -> dict:
        """Record that a call is about to go out, and against which chain."""
        self._require_kind(kind)
        route = route_for(kind)
        return self._emit(
            "model_request",
            {
                "task_kind": kind.value,
                "model_chain": list(route.models),
                "timeout_s": route.timeout_s,
                "max_output_tokens": route.max_output_tokens,
            },
            model=route.model,
        )

    def record_response(
        self,
        kind: TaskKind,
        *,
        requested_model: str,
        served_model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_s: float,
    ) -> dict:
        """Record an answered call.

        ``actor.model`` carries the model that *answered*, not the one that was
        asked for -- attributing the work to the requested model would make
        every downstream report wrong whenever the chain fell over.
        """
        self._require_kind(kind)
        fallback_used = served_model != requested_model

        self._calls += 1
        self._prompt_tokens += prompt_tokens
        self._completion_tokens += completion_tokens
        self._fallbacks += 1 if fallback_used else 0

        return self._emit(
            "model_response",
            {
                "task_kind": kind.value,
                "requested_model": requested_model,
                "served_model": served_model,
                "fallback_used": fallback_used,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "latency_s": round(latency_s, 3),
                # Recorded rather than omitted: the day a paid model enters the
                # table, the field is already there to compare against.
                "cost_usd": 0.0 if _is_free(served_model) else None,
            },
            model=served_model,
        )

    def record_failure(self, kind: TaskKind, *, error: BaseException) -> dict:
        """Record a call that never produced an answer."""
        self._require_kind(kind)
        route = route_for(kind)
        return self._emit(
            "model_response",
            {
                "task_kind": kind.value,
                "model_chain": list(route.models),
                "error_type": type(error).__name__,
                "error": str(error),
            },
            model=route.model,
            result_status="failure",
        )

    # --- queries ---------------------------------------------------------

    @property
    def totals(self) -> dict:
        """Running counts for this session."""
        return {
            "calls": self._calls,
            "prompt_tokens": self._prompt_tokens,
            "completion_tokens": self._completion_tokens,
            "fallbacks": self._fallbacks,
        }
