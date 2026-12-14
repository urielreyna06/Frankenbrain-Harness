"""T02: update_session_pack must share the writer lock's critical section.

The precondition checks (expect_head, dirty target) and the replace must run
under the same cross-process lock as every other note write. Otherwise two
concurrent callers can both pass the checks and interleave their writes, and a
caller can write while another process holds the lock.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from src.update_session_pack import update_session_pack
from src.vault_lock import LockTimeout, writer_lock


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "20_Checkpoints").mkdir(parents=True)
    (vault / "20_Checkpoints" / "cp.md").write_text(
        "---\ntitle: A Checkpoint\ntype: checkpoint\n---\n\n# A Checkpoint\n",
        encoding="utf-8",
    )
    return vault


def _git_vault(tmp_path: Path) -> Path:
    vault = _vault(tmp_path)
    (vault / "00_System").mkdir(parents=True)
    (vault / "00_System" / "session-pack.md").write_text("first\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(vault)], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(vault), "config", "user.email", "t@t"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(vault), "config", "user.name", "t"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True
    )
    subprocess.run(
        ["git", "-C", str(vault), "commit", "-qm", "initial"],
        check=True,
        capture_output=True,
    )
    return vault


def _hold_lock_script(vault: Path, seconds: float) -> str:
    """A separate *process* that holds the lock. Threads would not prove
    anything: the defect being closed is cross-process."""
    return textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(Path.cwd())!r})
        from pathlib import Path
        from src.vault_lock import writer_lock

        with writer_lock(Path({str(vault)!r})):
            print("HELD", flush=True)
            time.sleep({seconds})
        """)


def test_update_session_pack_is_serialised_by_the_lock(tmp_path: Path):
    """While another process holds the writer lock, update_session_pack must
    be refused, not silently allowed through."""
    vault = _vault(tmp_path)
    holder = subprocess.Popen(
        [sys.executable, "-c", _hold_lock_script(vault, 5.0)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "HELD"

        with pytest.raises(LockTimeout):
            update_session_pack(
                vault, "cp", ["- x"], [], test_count=1, lock_timeout=0.5
            )
    finally:
        holder.kill()
        holder.wait()


def test_lock_is_released_when_the_pack_write_is_refused(tmp_path: Path):
    """A refused write (dirty target) must not leak the lock."""
    vault = _git_vault(tmp_path)
    (vault / "00_System" / "session-pack.md").write_text("edited\n", encoding="utf-8")

    with pytest.raises(Exception):
        update_session_pack(
            vault,
            "cp",
            ["- x"],
            [],
            test_count=1,
            expect_head="0" * 40,
            lock_timeout=2.0,
        )

    with writer_lock(vault, timeout=2.0):  # must not hang
        pass


def test_concurrent_session_pack_writers_never_interleave(tmp_path: Path):
    """Two processes writing the pack must produce one whole write, not a
    blend of both. A non-git vault keeps the dirty-target check out of the
    way so the lock is what serialises the two writers."""
    vault = _vault(tmp_path)
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(Path.cwd())!r})
        from pathlib import Path
        from src.update_session_pack import update_session_pack

        marker = sys.argv[1]
        update_session_pack(
            Path({str(vault)!r}), "cp", ["- " + marker * 20000], [],
            test_count=1, lock_timeout=30.0,
        )
        """)

    writers = [
        subprocess.Popen([sys.executable, "-c", script, marker])
        for marker in ("A", "B")
    ]
    for writer in writers:
        assert writer.wait(timeout=60) == 0

    written = (vault / "00_System" / "session-pack.md").read_text(encoding="utf-8")
    has_a = ("A" * 20000) in written
    has_b = ("B" * 20000) in written
    assert has_a != has_b, "writers interleaved: both markers present"
