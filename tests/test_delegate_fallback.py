"""B21 T3: failure classification and bounded fallback policy."""

from __future__ import annotations

import json

import subprocess

import pytest

from src.delegate_fallback import Action, FallbackPolicy, classify_failure, next_action
from tests.fixtures_delegate import make_fake_run

KINDS = (
    "ok",
    "transient",
    "quota",
    "trust",
    "scope",
    "malformed",
    "timeout",
    "nonzero",
)


def _classify_from_fake(mode: str) -> str:
    try:
        done = make_fake_run(mode)(["cli"], timeout=1)
    except subprocess.TimeoutExpired:
        return classify_failure(None, "", timed_out=True)
    return classify_failure(done.returncode, done.stderr, stdout=done.stdout)


@pytest.mark.parametrize(
    "mode,kind",
    [
        ("ok", "ok"),
        ("429", "quota"),
        ("trust_denied", "trust"),
        ("timeout", "timeout"),
        ("malformed_json", "malformed"),
        ("nonzero", "nonzero"),
    ],
)
def test_classify_matches_fake_cli(mode, kind):
    assert _classify_from_fake(mode) == kind


@pytest.mark.parametrize("marker", ["503", "overloaded", "ECONNRESET"])
def test_explicit_transient_markers_classified_transient(marker):
    assert classify_failure(1, f"Error: {marker}") == "transient"


def test_scope_violation_classified_scope():
    assert classify_failure(1, "path is outside scope") == "scope"


@pytest.mark.parametrize(
    "kind", ["ok", "quota", "trust", "scope", "malformed", "nonzero"]
)
def test_non_transient_errors_never_retry(kind):
    for attempt in (1, 2, 3):
        assert next_action(kind, attempt, FallbackPolicy()).kind != "retry"


@pytest.mark.parametrize("kind", ["timeout", "transient"])
def test_retryable_kinds_retry_only_below_max_attempts(kind):
    policy = FallbackPolicy(max_attempts=2)
    assert next_action(kind, 1, policy).kind == "retry"
    assert next_action(kind, 2, policy).kind == "stop"
    assert next_action(kind, 9, policy).kind == "stop"


@pytest.mark.parametrize("kind", KINDS)
def test_never_retry_at_or_past_max_attempts(kind):
    policy = FallbackPolicy(max_attempts=1, alt_routes=("b",))
    assert next_action(kind, 1, policy).kind != "retry"


def test_quota_without_authorized_alternative_stops():
    action = next_action("quota", 1, FallbackPolicy())
    assert action.kind == "stop" and action.route is None and action.reason


def test_quota_with_alternative_switches_and_records_transition():
    policy = FallbackPolicy(alt_routes=("opencode", "other"))
    first = next_action("quota", 1, policy)
    assert first == Action("switch_route", "opencode", first.reason)
    assert "quota" in first.reason and "opencode" in first.reason
    second = next_action("quota", 2, policy, used_routes=("opencode",))
    assert second.kind == "switch_route" and second.route == "other"
    last = next_action("quota", 3, policy, used_routes=("opencode", "other"))
    assert last.kind == "stop"


def test_dataclasses_are_frozen():
    with pytest.raises(AttributeError):
        FallbackPolicy().max_attempts = 5
    with pytest.raises(AttributeError):
        Action("stop", None, "x").kind = "retry"


def test_port_number_containing_429_is_not_quota():
    assert classify_failure(1, "connect to port 5429 failed") == "nonzero"
    assert classify_failure(1, "pid 15039 died") == "nonzero"


def test_exit_zero_with_is_error_json_is_never_ok():
    out = json.dumps({"is_error": True, "result": "Error: 429 rate_limit"})
    assert classify_failure(0, "", False, out) == "quota"
    out = json.dumps({"is_error": True, "result": "workspace trust required"})
    assert classify_failure(0, "", False, out) == "trust"
    out = json.dumps({"is_error": True, "result": "weird"})
    assert classify_failure(0, "", False, out) == "nonzero"
    assert classify_failure(0, "", False, '{"is_error": false}') == "ok"
