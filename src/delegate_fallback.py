"""B21 delegation failure policy: classify a failed CLI run, pick the next step.

Deterministic and conservative: only ``timeout`` and explicit transient markers
retry; ``quota`` may switch to an explicitly authorized alternative route;
everything else (including unknown nonzero exits) stops.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal

Kind = Literal[
    "ok", "transient", "quota", "trust", "scope", "malformed", "timeout", "nonzero"
]

_QUOTA = (r"\b429\b", r"\brate[_ ]limit", r"\bquota\b")
_TRUST = (r"workspace trust", r"trust required", r"not trusted")
_SCOPE = (r"outside scope", r"out of scope", r"scope violation")
_TRANSIENT = (r"\b503\b", r"\boverloaded\b", r"ECONNRESET")
_RETRYABLE = ("timeout", "transient")


def _has(text: str, markers: tuple[str, ...]) -> bool:
    return any(re.search(m, text, re.IGNORECASE) for m in markers)


def _classify_text(text: str) -> Kind:
    # Order matters: trust/scope are hard stops, checked before quota/transient.
    for kind, markers in (
        ("trust", _TRUST),
        ("scope", _SCOPE),
        ("quota", _QUOTA),
        ("transient", _TRANSIENT),
    ):
        if _has(text, markers):
            return kind  # type: ignore[return-value]
    return "nonzero"


def _is_error_text(stdout: str) -> str | None:
    """Error text of an ``is_error: true`` JSON payload, else ``None``."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    if isinstance(data, dict) and data.get("is_error") is True:
        return str(data.get("result") or data.get("error") or "")
    return None


def classify_failure(
    returncode: int | None,
    stderr: str,
    timed_out: bool = False,
    stdout: str | None = None,
) -> Kind:
    """Classify one CLI attempt.

    Malformed output is detected inside this function: pass ``stdout`` and a
    zero exit whose stdout is not valid JSON yields ``malformed``. With
    ``stdout=None`` the output is not inspected and a zero exit is ``ok``.
    """
    if timed_out:
        return "timeout"
    if returncode == 0:
        if stdout is not None:
            try:
                json.loads(stdout)
            except ValueError:
                return "malformed"
            error_text = _is_error_text(stdout)
            if error_text is not None:
                return _classify_text(error_text)
        return "ok"
    return _classify_text(stderr or "")


def classify_plain_output(stdout: str) -> Kind:
    """Classify a zero-exit plain-text answer (``codex exec``)."""
    if not stdout.strip():
        return "malformed"  # No answer was produced.
    error_text = _is_error_text(stdout)
    return "ok" if error_text is None else _classify_text(error_text)


@dataclass(frozen=True)
class FallbackPolicy:
    max_attempts: int = 2
    alt_routes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Action:
    kind: Literal["retry", "stop", "switch_route"]
    route: str | None
    reason: str


def next_action(
    kind: str,
    attempt: int,
    policy: FallbackPolicy,
    used_routes: tuple[str, ...] = (),
) -> Action:
    """Decide the next step after attempt number ``attempt`` (1-based) failed.

    ``retry`` is never returned once ``attempt >= policy.max_attempts``.
    """
    if kind in _RETRYABLE:
        if attempt < policy.max_attempts:
            return Action(
                "retry", None, f"{kind}: attempt {attempt} of {policy.max_attempts}"
            )
        return Action(
            "stop", None, f"{kind}: max attempts ({policy.max_attempts}) reached"
        )
    if kind == "quota":
        for route in policy.alt_routes:
            if route not in used_routes:
                return Action(
                    "switch_route",
                    route,
                    f"quota: switching to authorized route {route}",
                )
        return Action("stop", None, "quota: no authorized alternative route left")
    return Action("stop", None, f"{kind}: not retryable")
