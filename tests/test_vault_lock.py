"""Tests for src/vault_lock.py -- the cross-process writer lock (U-LOCK-01/B13)."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from src.vault_lock import (
    LOCK_RELATIVE_PATH,
    LockTimeout,
    lock_path_for,
    writer_lock,
)


def _hold_lock_script(vault: Path, seconds: float) -> str:
    """A separate *process* that holds the lock. Threads would not prove
    anything: the defect being closed is cross-process, and two threads in one
    interpreter can share a lock that two processes cannot."""
    return textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(Path.cwd())!r})
        from pathlib import Path
        from src.vault_lock import writer_lock

        with writer_lock(Path({str(vault)!r})):
            print("HELD", flush=True)
            time.sleep({seconds})
        """)


# --- basic acquisition ----------------------------------------------------


def test_lock_file_lives_under_the_frankenbrain_directory(tmp_path: Path):
    assert lock_path_for(tmp_path) == tmp_path / LOCK_RELATIVE_PATH
    assert ".frankenbrain" in str(LOCK_RELATIVE_PATH)


def test_acquiring_the_lock_creates_the_lock_file(tmp_path: Path):
    with writer_lock(tmp_path):
        assert lock_path_for(tmp_path).exists()


def test_the_lock_can_be_reacquired_after_release(tmp_path: Path):
    with writer_lock(tmp_path):
        pass

    with writer_lock(tmp_path):  # must not hang or raise
        pass


def test_the_lock_is_released_when_the_body_raises(tmp_path: Path):
    # Arrange / Act
    with pytest.raises(RuntimeError):
        with writer_lock(tmp_path):
            raise RuntimeError("boom")

    # Assert -- a leaked lock would make this hang until timeout
    with writer_lock(tmp_path, timeout=2.0):
        pass


# --- the actual defect: two processes -------------------------------------


def test_a_second_process_cannot_hold_the_lock_at_the_same_time(tmp_path: Path):
    # Arrange -- start a process that grabs the lock and keeps it
    holder = subprocess.Popen(
        [sys.executable, "-c", _hold_lock_script(tmp_path, 5.0)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "HELD"

        # Act / Assert -- we must be refused, not silently allowed through
        with pytest.raises(LockTimeout):
            with writer_lock(tmp_path, timeout=0.5):
                pass
    finally:
        holder.kill()
        holder.wait()


def test_the_lock_is_granted_once_the_holding_process_exits(tmp_path: Path):
    holder = subprocess.Popen(
        [sys.executable, "-c", _hold_lock_script(tmp_path, 0.3)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == "HELD"
    holder.wait(timeout=10)

    with writer_lock(tmp_path, timeout=5.0):  # must succeed now
        pass


def test_a_killed_holder_does_not_wedge_the_lock_forever(tmp_path: Path):
    """flock is released by the kernel on process death. A lock built on a
    stale PID file would deadlock here instead."""
    holder = subprocess.Popen(
        [sys.executable, "-c", _hold_lock_script(tmp_path, 30.0)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline().strip() == "HELD"

    holder.kill()
    holder.wait(timeout=10)

    with writer_lock(tmp_path, timeout=5.0):
        pass


# --- timeout behaviour ----------------------------------------------------


def test_lock_timeout_names_the_vault_and_the_wait(tmp_path: Path):
    holder = subprocess.Popen(
        [sys.executable, "-c", _hold_lock_script(tmp_path, 5.0)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        holder.stdout.readline()

        with pytest.raises(LockTimeout) as excinfo:
            with writer_lock(tmp_path, timeout=0.3):
                pass

        assert str(tmp_path) in str(excinfo.value)
    finally:
        holder.kill()
        holder.wait()


def test_write_note_file_is_serialised_by_the_lock(tmp_path: Path):
    """The guard's whole check-then-write sequence must be inside the lock,
    not just the replace. Otherwise the HEAD it checked is stale by the time
    it writes."""
    from src._vault import write_note_file

    holder = subprocess.Popen(
        [sys.executable, "-c", _hold_lock_script(tmp_path, 5.0)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "HELD"

        with pytest.raises(LockTimeout):
            write_note_file(tmp_path, "note.md", "content\n", lock_timeout=0.5)
    finally:
        holder.kill()
        holder.wait()


def test_concurrent_writers_never_interleave_their_content(tmp_path: Path):
    """Two processes writing the same note must produce one whole write, not
    a blend of both."""
    # Arrange -- content big enough that an unsynchronised write would tear
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(Path.cwd())!r})
        from pathlib import Path
        from src._vault import write_note_file

        marker = sys.argv[1]
        write_note_file(
            Path({str(tmp_path)!r}), "shared.md", (marker * 20000) + "\\n",
            force=True, lock_timeout=30.0,
        )
        """)

    # Act -- start both at once
    writers = [
        subprocess.Popen([sys.executable, "-c", script, marker])
        for marker in ("A", "B")
    ]
    for writer in writers:
        assert writer.wait(timeout=60) == 0

    # Assert -- the file is exactly one writer's output
    written = (tmp_path / "shared.md").read_text(encoding="utf-8")
    assert written in ("A" * 20000 + "\n", "B" * 20000 + "\n")


def test_a_lock_timeout_is_recorded_as_a_rejection(tmp_path: Path):
    """B13 asks for rejection telemetry, not just a refusal. A writer that is
    losing races silently looks identical to one that is not writing."""
    from src._vault import write_note_file
    from src.telemetry import parse_events

    vault = tmp_path / "vault"
    vault.mkdir()
    log = tmp_path / "events.jsonl"

    holder = subprocess.Popen(
        [sys.executable, "-c", _hold_lock_script(vault, 5.0)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        holder.stdout.readline()

        with pytest.raises(LockTimeout):
            write_note_file(vault, "n.md", "c\n", lock_timeout=0.3, telemetry_log=log)
    finally:
        holder.kill()
        holder.wait()

    events = parse_events(log).events
    assert [e["payload"]["reason"] for e in events] == ["writer_lock_timeout"]
    assert events[0]["payload"]["retryable"] is True


def test_no_telemetry_is_written_when_no_log_is_given(tmp_path: Path):
    """Telemetry stays opt-in: the 1000+ existing callers pass no log."""
    from src._vault import write_note_file

    write_note_file(tmp_path, "n.md", "c\n")

    assert not (tmp_path / "events.jsonl").exists()


def test_waiting_returns_promptly_rather_than_burning_the_full_timeout(
    tmp_path: Path,
):
    holder = subprocess.Popen(
        [sys.executable, "-c", _hold_lock_script(tmp_path, 0.5)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        holder.stdout.readline()

        started = time.monotonic()
        with writer_lock(tmp_path, timeout=10.0):
            waited = time.monotonic() - started

        assert waited < 5.0  # acquired soon after the holder let go
    finally:
        holder.kill()
        holder.wait()
