"""The only module in this repository that imports the OpenAI SDK.

Keeping the import in one place is what makes the dependency reversible: swap
this file and nothing else in the project knows which transport was used. The
SDK earns its place by supplying retry-with-backoff, connection pooling and
timeout handling that P1 ("do not rebuild what is already solved") says we have
no business writing ourselves.

Contract, deliberately narrow:

* Reads ``OPENROUTER_API_KEY`` from the environment. Never from a file, never
  from an argument, never logged.
* Returns text. It does **not** write the vault -- that stays with the bridges,
  so the vault keeps exactly one authoritative writer (SOUL P3).

Smoke test (needs a real key and spends real credit)::

    OPENROUTER_API_KEY=sk-or-... python -m src.mi_orquestador.client --smoke
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from dataclasses import dataclass

try:  # pragma: no cover - import shim matching the rest of ``src``
    from src.mi_orquestador.errors import (
        AuthError,
        NoCreditError,
        OrquestadorError,
        RateLimited,
        UpstreamError,
    )
    from src.mi_orquestador.quota import QuotaGuard
    from src.mi_orquestador.routes import Route, TaskKind, route_for
    from src.mi_orquestador.sessions import SessionRecorder
except ImportError:  # pragma: no cover
    from mi_orquestador.errors import (  # type: ignore[no-redef]
        AuthError,
        NoCreditError,
        OrquestadorError,
        RateLimited,
        UpstreamError,
    )
    from mi_orquestador.quota import QuotaGuard  # type: ignore[no-redef]
    from mi_orquestador.routes import (  # type: ignore[no-redef]
        Route,
        TaskKind,
        route_for,
    )
    from mi_orquestador.sessions import SessionRecorder  # type: ignore[no-redef]

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"

#: Name of the environment variable holding the credential. The value is never
#: echoed, so this constant is the only key-shaped string in the module.
API_KEY_ENV = "OPENROUTER_API_KEY"

#: Retries handled by :func:`complete`'s own loop, one quota reservation per
#: network attempt. The SDK is configured with ``max_retries=0`` so it never
#: retries behind the quota's back -- a single high-level call may send up to
#: ``MAX_RETRIES + 1`` requests, and each one is reserved (H08).
MAX_RETRIES = 3


@dataclass(frozen=True)
class Completion:
    """One model answer plus what it cost to get it."""

    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_s: float


def api_key() -> str:
    """Return the OpenRouter key, or raise :class:`AuthError`.

    Fails before any client is constructed so a missing key surfaces as a clear
    message rather than a 401 from the far end.
    """
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        raise AuthError(
            f"{API_KEY_ENV} is not set. Export it, or source a .env that does."
        )
    return key


def build_client(*, timeout_s: float):
    """Construct an SDK client pointed at OpenRouter.

    ``max_retries=0``: retries live in :func:`complete`, where each attempt is
    reserved against the quota. Letting the SDK retry would send requests the
    quota never counted (H08).
    """
    import openai  # imported here so a missing SDK fails at use, not at import

    return openai.OpenAI(
        api_key=api_key(),
        base_url=OPENROUTER_BASE_URL,
        timeout=timeout_s,
        max_retries=0,
    )


def _backoff(attempt: int) -> float:
    """Seconds to wait before retry ``attempt`` (1-indexed)."""
    return min(2.0 ** (attempt - 1), 8.0)


def _translate(exc: Exception) -> OrquestadorError:
    """Map an SDK exception onto this project's typed failures.

    The SDK's own message is preserved; it never contains the key.
    """
    import openai

    if isinstance(exc, openai.AuthenticationError) or isinstance(
        exc, openai.PermissionDeniedError
    ):
        return AuthError(str(exc))
    if isinstance(exc, openai.RateLimitError):
        return RateLimited(str(exc))
    status = getattr(exc, "status_code", None)
    if status == 402:
        return NoCreditError("OpenRouter account is out of credit (402)")
    return UpstreamError(str(exc))


def complete(
    prompt: str,
    kind: TaskKind,
    *,
    system: str | None = None,
    client=None,
    guard: QuotaGuard | None = None,
    recorder: SessionRecorder | None = None,
    sleep=time.sleep,
) -> Completion:
    """Send *prompt* to the model chain that :mod:`routes` assigns to *kind*.

    *client* is injectable so tests can exercise this without a network call.
    *guard* defaults to a real :class:`QuotaGuard`; pass one explicitly to share
    counting across calls, or a throwaway to opt out of persistence. *sleep* is
    injectable so tests can skip the retry backoff.

    Each network attempt is reserved against the quota *before* it goes out
    (:meth:`QuotaGuard.reserve`), so a retried call counts every attempt, not
    just the high-level call (H08). Transient failures (429, 5xx) are retried
    up to :data:`MAX_RETRIES` times; auth, credit, and quota failures are not.

    Raises :class:`~errors.QuotaExceeded` *before* sending when a free-tier
    ceiling is reached.
    """
    route: Route = route_for(kind)
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    active = client if client is not None else build_client(timeout_s=route.timeout_s)
    counter = guard if guard is not None else QuotaGuard()
    log = recorder if recorder is not None else SessionRecorder()

    log.record_request(kind)

    started = time.monotonic()
    attempts = 0
    while True:
        attempts += 1
        counter.reserve()
        try:
            response = active.chat.completions.create(
                model=route.model,
                messages=messages,
                max_tokens=route.max_output_tokens,
                # OpenRouter's native failover: if the head of the chain is gone
                # or rate-limited, it tries the rest in order. Free ids get
                # withdrawn without notice, so a single id would be a single
                # point of failure.
                extra_body={"models": list(route.models)},
            )
            break
        except Exception as exc:  # translated, then re-raised as a typed failure
            failure = _translate(exc)
            if attempts <= MAX_RETRIES and isinstance(
                failure, (RateLimited, UpstreamError)
            ):
                sleep(_backoff(attempts))
                continue
            log.record_failure(kind, error=failure)
            raise failure from exc

    latency_s = time.monotonic() - started

    usage = getattr(response, "usage", None)
    completion = Completion(
        text=response.choices[0].message.content or "",
        # What actually answered, which after a fallback is not route.model.
        model=getattr(response, "model", route.model),
        prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
        completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
        latency_s=latency_s,
    )
    log.record_response(
        kind,
        requested_model=route.model,
        served_model=completion.model,
        prompt_tokens=completion.prompt_tokens,
        completion_tokens=completion.completion_tokens,
        latency_s=completion.latency_s,
    )
    return completion


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="OpenRouter client. Use --smoke to verify the transport."
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Send one cheap real request and print the answer.",
    )
    parser.add_argument(
        "--kind",
        default=TaskKind.RESUMEN.value,
        choices=[k.value for k in TaskKind],
        help="Task kind, which selects the model (default: resumen).",
    )
    parser.add_argument("--prompt", default="Responde exactamente: OK")
    args = parser.parse_args(argv)

    if not args.smoke:
        parser.print_help()
        return 0

    kind = TaskKind(args.kind)
    route = route_for(kind)
    recorder = SessionRecorder()
    try:
        result = complete(args.prompt, kind, recorder=recorder)
    except OrquestadorError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"logged to: {recorder.log_path}", file=sys.stderr)
        return 1

    fell_over = " (FALLBACK)" if result.model != route.model else ""
    print(f"route    : {kind.value} -> {route.model}")
    print(f"served by: {result.model}{fell_over}")
    print(f"tokens   : in={result.prompt_tokens} out={result.completion_tokens}")
    print(f"latency  : {result.latency_s:.2f}s")
    print(f"session  : {recorder.session_id} -> {recorder.log_path}")
    print(f"answer   : {result.text.strip()}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
