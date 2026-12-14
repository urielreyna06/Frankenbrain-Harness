"""Tests for the delegation token budget guard."""

from __future__ import annotations

import pytest

from src.delegate_budget import Budget, estimate_tokens


def test_stops_at_or_before_limit_across_retries():
    # Arrange
    budget = Budget(limit=100)
    attempt_estimate = 30
    attempts_started = 0

    # Act: simulate a retry loop that checks the budget before each attempt.
    while attempts_started < 10 and not budget.would_exceed(attempt_estimate):
        budget = budget.charge(attempt_estimate, failed=True)
        attempts_started += 1

    # Assert
    assert budget.spent <= budget.limit
    assert budget.spent == 90
    assert budget.remaining == 10
    assert attempts_started == 3


def test_failed_attempts_count_toward_budget():
    # Arrange
    budget = Budget(limit=50)

    # Act
    budget = budget.charge(20, failed=True)
    budget = budget.charge(20, failed=False)

    # Assert
    assert budget.spent == 40
    assert budget.remaining == 10
    assert budget.charges == ((20, True), (20, False))


def test_observed_cost_recorded():
    # Arrange
    budget = Budget(limit=1000)

    # Act
    budget = budget.charge(estimate=400, reported=120)

    # Assert
    assert budget.spent == 120
    assert budget.estimated is False
    assert budget.charges == ((120, False),)


def test_unreported_cost_falls_back_to_estimate_and_flags_it():
    # Arrange
    budget = Budget(limit=1000)

    # Act
    budget = budget.charge(estimate=400)

    # Assert
    assert budget.spent == 400
    assert budget.estimated is True


def test_charge_returns_new_instance_without_mutation():
    # Arrange
    original = Budget(limit=100)

    # Act
    updated = original.charge(10)

    # Assert
    assert updated is not original
    assert original.spent == 0
    assert original.charges == ()
    assert original.estimated is False
    assert updated.spent == 10


def test_estimate_tokens_bytes_div_4():
    # Arrange
    text = "abcdefghi"  # 9 bytes

    # Act
    tokens = estimate_tokens(text)

    # Assert
    assert tokens == 3  # ceil(9 / 4)


def test_estimate_tokens_counts_utf8_bytes():
    # Arrange
    text = "ñ" * 4  # 4 characters, 8 bytes in UTF-8

    # Act
    tokens = estimate_tokens(text)

    # Assert
    assert tokens == 2


@pytest.mark.parametrize("limit", [0, -1])
def test_invalid_limit_rejected(limit):
    # Arrange / Act / Assert
    with pytest.raises(ValueError):
        Budget(limit=limit)
