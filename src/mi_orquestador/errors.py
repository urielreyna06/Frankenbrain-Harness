"""Typed failures for the OpenRouter path.

The Ollama bridge collapsed every transport problem into ``model_unavailable``
because a CLI subprocess only fails one way. HTTP fails several ways that call
for different responses -- a missing key is the operator's problem, an empty
balance is a billing problem, a 429 is a pacing problem, a 5xx is somebody
else's outage. Keeping them apart is what lets a caller react correctly.

No message in this module ever interpolates the API key.
"""

from __future__ import annotations


class OrquestadorError(Exception):
    """Base class for every failure raised by ``mi_orquestador``."""


class AuthError(OrquestadorError):
    """The API key is missing, malformed, or rejected (HTTP 401/403)."""


class NoCreditError(OrquestadorError):
    """The OpenRouter account is out of credit (HTTP 402)."""


class RateLimited(OrquestadorError):
    """The request was throttled (HTTP 429)."""


class UpstreamError(OrquestadorError):
    """OpenRouter or the underlying provider failed (HTTP 5xx, timeouts)."""


class QuotaExceeded(OrquestadorError):
    """A free-tier request ceiling was reached before this call ran.

    Raised *before* the request leaves, not after. The project runs on ``:free``
    models, so the scarce resource is requests (20/minute, 1000/day), not
    dollars -- and a ceiling discovered from a 429 has already been crossed.
    """


class QuotaStateError(OrquestadorError):
    """The quota state file is corrupt, unreadable, or unwritable.

    Raised instead of silently resetting the count: a quota that cannot be
    verified must not pass the ceiling because its ledger disappeared.
    """
