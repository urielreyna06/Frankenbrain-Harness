"""Tests for the free-tier request quota guard.

Running on free models removes the dollar cost but not the ceiling: OpenRouter
caps free usage at 20 requests/minute and 1000/day (50/day for an account that
has never bought credit). The guard counts requests and refuses *before* the
call goes out, because a limit discovered from a 429 is not a limit, it is a
symptom.
"""

import json
import time

import pytest

from src.mi_orquestador.errors import QuotaExceeded, QuotaStateError
from src.mi_orquestador.quota import DAILY_LIMIT_DEFAULT, PER_MINUTE_LIMIT, QuotaGuard


def test_a_fresh_guard_allows_a_request(tmp_path):
    # Arrange
    guard = QuotaGuard(state_path=tmp_path / "q.json")

    # Act
    guard.check()

    # Assert -- no exception is the assertion; nothing is spent until record()
    assert guard.used_today == 0


def test_recording_increments_the_daily_count(tmp_path):
    # Arrange
    guard = QuotaGuard(state_path=tmp_path / "q.json")

    # Act
    guard.record(now=100.0)
    guard.record(now=101.0)

    # Assert
    assert guard.used_today == 2


def test_check_raises_once_the_daily_limit_is_reached(tmp_path):
    # Arrange
    guard = QuotaGuard(state_path=tmp_path / "q.json", daily_limit=3)
    for i in range(3):
        guard.record(now=float(i))

    # Act / Assert
    with pytest.raises(QuotaExceeded):
        guard.check(now=10.0)


def test_check_raises_when_the_minute_window_is_full(tmp_path):
    # Arrange -- 20 requests inside the same 60s window.
    guard = QuotaGuard(state_path=tmp_path / "q.json", daily_limit=10_000)
    for i in range(PER_MINUTE_LIMIT):
        guard.record(now=1000.0 + i * 0.1)

    # Act / Assert
    with pytest.raises(QuotaExceeded):
        guard.check(now=1002.0)


def test_the_minute_window_slides(tmp_path):
    # Arrange
    guard = QuotaGuard(state_path=tmp_path / "q.json", daily_limit=10_000)
    for i in range(PER_MINUTE_LIMIT):
        guard.record(now=1000.0 + i * 0.1)

    # Act -- 61s later the window has emptied.
    guard.check(now=1062.0)

    # Assert
    assert guard.used_this_minute(now=1062.0) == 0


def test_state_survives_a_new_guard_on_the_same_path(tmp_path):
    # Arrange
    path = tmp_path / "q.json"
    QuotaGuard(state_path=path).record(now=time.time())

    # Act
    reopened = QuotaGuard(state_path=path)

    # Assert -- the daily ceiling is meaningless if each process starts at zero.
    assert reopened.used_today == 1


def test_a_corrupt_state_file_fails_explicitly(tmp_path):
    # Arrange
    path = tmp_path / "q.json"
    path.write_text("{not json", encoding="utf-8")

    # Act / Assert -- a quota we cannot verify must not silently reset to zero,
    # or a corrupt file would let the caller blow through the ceiling.
    with pytest.raises(QuotaStateError):
        QuotaGuard(state_path=path)


def test_the_daily_count_resets_on_a_new_date(tmp_path):
    # Arrange
    path = tmp_path / "q.json"
    guard = QuotaGuard(state_path=path)
    guard.record(now=5.0)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["date"] = "1999-01-01"
    path.write_text(json.dumps(payload), encoding="utf-8")

    # Act
    reopened = QuotaGuard(state_path=path)

    # Assert
    assert reopened.used_today == 0


def test_the_default_daily_limit_matches_the_funded_free_tier(tmp_path):
    # Arrange / Act / Assert -- 1000/day applies once the account has ever
    # bought credit; 50/day otherwise. Override via OPENROUTER_DAILY_REQUESTS.
    assert DAILY_LIMIT_DEFAULT == 1000


# --- reserve: the atomic enforcement path ----------------------------------


def test_reserve_counts_one_request(tmp_path):
    # Arrange
    guard = QuotaGuard(state_path=tmp_path / "q.json")

    # Act
    guard.reserve(now=1000.0)

    # Assert -- unlike check(), reserve() both verifies and counts.
    assert guard.used_today == 1


def test_reserve_is_atomic_check_and_record(tmp_path):
    # Arrange
    guard = QuotaGuard(state_path=tmp_path / "q.json", daily_limit=2)
    guard.reserve(now=1000.0)
    guard.reserve(now=1001.0)

    # Act / Assert -- the refused attempt neither passes nor counts.
    with pytest.raises(QuotaExceeded):
        guard.reserve(now=1002.0)
    assert guard.used_today == 2


def test_reserve_raises_when_the_minute_window_is_full(tmp_path):
    # Arrange
    guard = QuotaGuard(state_path=tmp_path / "q.json", daily_limit=10_000)
    for i in range(PER_MINUTE_LIMIT):
        guard.reserve(now=1000.0 + i * 0.1)

    # Act / Assert
    with pytest.raises(QuotaExceeded):
        guard.reserve(now=1002.0)


def test_two_instances_on_the_same_path_do_not_lose_updates(tmp_path):
    # Arrange -- two guards, same state file, as two processes would share it.
    path = tmp_path / "q.json"
    first = QuotaGuard(state_path=path)
    second = QuotaGuard(state_path=path)
    now = time.time()

    # Act -- each reserve re-reads under the lock, so no update is lost.
    first.reserve(now=now)
    second.reserve(now=now + 1.0)
    first.reserve(now=now + 2.0)

    # Assert -- the persisted ledger holds all three updates.
    final = QuotaGuard(state_path=path)
    assert final.used_today == 3


# --- UTC persistence across restart ----------------------------------------


def test_persisted_timestamps_are_utc_portable_across_restart(tmp_path):
    # Arrange -- a monotonic clock would be meaningless after a reboot; the
    # persisted window must survive a fresh guard on the same file.
    path = tmp_path / "q.json"
    now = time.time()
    QuotaGuard(state_path=path).reserve(now=now)

    # Act
    reopened = QuotaGuard(state_path=path)

    # Assert
    assert reopened.used_this_minute(now=now + 1.0) == 1
    assert reopened.used_this_minute(now=now + 61.0) == 0


# --- explicit failure ------------------------------------------------------


def test_unwritable_state_fails_explicitly(tmp_path):
    # Arrange -- the state path's parent is a regular file, so mkdir fails.
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")

    # Act / Assert -- losing the count must not silently pass the ceiling.
    with pytest.raises(QuotaStateError):
        QuotaGuard(state_path=blocker / "q.json")


def test_unwritable_save_fails_explicitly(tmp_path):
    # Arrange -- write once, then make the state file read-only.
    path = tmp_path / "q.json"
    guard = QuotaGuard(state_path=path)
    guard.reserve(now=time.time())
    path.chmod(0o444)
    try:
        # Act / Assert -- a save that fails must not silently drop the count.
        with pytest.raises(QuotaStateError):
            guard.reserve(now=time.time())
    finally:
        path.chmod(0o644)


def test_missing_state_under_file_parent_is_not_a_fresh_start(tmp_path, monkeypatch):
    """Windows reports ENOENT for a child of a regular file."""
    from pathlib import Path

    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")

    def missing(*args, **kwargs):
        raise FileNotFoundError("Windows: path not found")

    monkeypatch.setattr(Path, "read_text", missing)
    with pytest.raises(QuotaStateError):
        QuotaGuard(state_path=blocker / "q.json")
