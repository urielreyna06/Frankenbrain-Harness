"""Tests for the OpenRouter client's per-attempt quota reservation.

The audit (H08) found that ``MAX_RETRIES=3`` on the SDK let one high-level call
send up to four network requests while the quota counted only one. The fix is
an explicit retry loop that reserves quota *per attempt*, so the ceiling is a
hard limit on network attempts, not on high-level calls.
"""

from __future__ import annotations

import openai
import pytest

from src.mi_orquestador.client import MAX_RETRIES, complete
from src.mi_orquestador.errors import AuthError, QuotaExceeded
from src.mi_orquestador.routes import TaskKind


class _FailingClient:
    """Fails the first ``failures`` calls, then answers."""

    def __init__(self, failures: int, error: Exception):
        self.failures = failures
        self.error = error
        self.calls = 0
        self.chat = self

    @property
    def completions(self):
        return self

    def create(self, **kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        message = type("M", (), {"content": "ok"})()
        choice = type("C", (), {"message": message})()
        usage = type("U", (), {"prompt_tokens": 1, "completion_tokens": 1})()
        return type(
            "R", (), {"choices": [choice], "usage": usage, "model": "x/y:free"}
        )()


class _CountingGuard:
    def __init__(self):
        self.reservations = 0

    def reserve(self, now=None):
        self.reservations += 1


class _NullRecorder:
    def record_request(self, kind):
        pass

    def record_response(self, kind, **kwargs):
        pass

    def record_failure(self, kind, **kwargs):
        pass


class _FakeRequest:
    pass


class _FakeHeaders:
    def get(self, key):
        return None


class _FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code
        self.request = _FakeRequest()
        self.headers = _FakeHeaders()


def _api_error(cls, status_code):
    """Build an openai API error with the response/body the SDK requires."""
    return cls("boom", response=_FakeResponse(status_code), body={})


def test_each_network_attempt_is_reserved():
    # Arrange -- two upstream failures, then an answer: three attempts.
    client = _FailingClient(failures=2, error=_api_error(openai.RateLimitError, 429))
    guard = _CountingGuard()

    # Act
    result = complete(
        "hi",
        TaskKind.RESUMEN,
        client=client,
        guard=guard,
        recorder=_NullRecorder(),
        sleep=lambda _: None,
    )

    # Assert -- every attempt was reserved, not just the high-level call.
    assert result.text == "ok"
    assert client.calls == 3
    assert guard.reservations == 3


def test_exhausted_retries_raise_and_reserve_every_attempt():
    # Arrange -- always fails: MAX_RETRIES retries plus the first attempt.
    client = _FailingClient(failures=999, error=_api_error(openai.RateLimitError, 429))
    guard = _CountingGuard()

    # Act / Assert
    with pytest.raises(Exception):
        complete(
            "hi",
            TaskKind.RESUMEN,
            client=client,
            guard=guard,
            recorder=_NullRecorder(),
            sleep=lambda _: None,
        )
    assert client.calls == MAX_RETRIES + 1
    assert guard.reservations == MAX_RETRIES + 1


def test_quota_exceeded_blocks_before_any_attempt():
    # Arrange
    class _BlockingGuard:
        def reserve(self, now=None):
            raise QuotaExceeded("daily limit reached")

    client = _FailingClient(failures=0, error=_api_error(openai.RateLimitError, 429))

    # Act / Assert -- the ceiling is checked before the request goes out.
    with pytest.raises(QuotaExceeded):
        complete(
            "hi",
            TaskKind.RESUMEN,
            client=client,
            guard=_BlockingGuard(),
            recorder=_NullRecorder(),
            sleep=lambda _: None,
        )
    assert client.calls == 0


def test_auth_errors_are_not_retried():
    # Arrange -- an auth failure is the operator's problem, not a transient.
    client = _FailingClient(
        failures=999, error=_api_error(openai.AuthenticationError, 401)
    )
    guard = _CountingGuard()

    # Act / Assert
    with pytest.raises(AuthError):
        complete(
            "hi",
            TaskKind.RESUMEN,
            client=client,
            guard=guard,
            recorder=_NullRecorder(),
            sleep=lambda _: None,
        )
    assert client.calls == 1
    assert guard.reservations == 1
