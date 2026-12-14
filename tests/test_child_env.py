"""build_child_env: allowlist, typed failure, no values in errors (openbao IP-2)."""

from __future__ import annotations

import pytest

from src.child_env import ChildEnvError, build_child_env

SOURCE = {"PATH": "/bin", "TOKEN_X": "fixture-value-123", "OTHER": "nope", "E": ""}


def test_unlisted_variable_does_not_reach_child() -> None:
    env = build_child_env(["PATH", "TOKEN_X"], SOURCE, ["PATH"])
    assert env == {"PATH": "/bin", "TOKEN_X": "fixture-value-123"}
    assert "OTHER" not in env


def test_missing_required_error_has_no_value() -> None:
    with pytest.raises(ChildEnvError) as err:
        build_child_env(["PATH", "NEEDED"], SOURCE, ["NEEDED"])
    assert "NEEDED" in str(err.value)
    assert "fixture-value-123" not in str(err.value)


def test_empty_required_value_rejected() -> None:
    with pytest.raises(ChildEnvError):
        build_child_env(["E"], SOURCE, ["E"])


def test_required_must_be_allowed() -> None:
    with pytest.raises(ChildEnvError):
        build_child_env(["PATH"], SOURCE, ["TOKEN_X"])


def test_optional_absent_or_empty_skipped_and_source_untouched() -> None:
    snapshot = dict(SOURCE)
    assert build_child_env(["E", "ABSENT"], SOURCE, []) == {}
    assert SOURCE == snapshot
