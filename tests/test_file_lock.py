"""Portable lock regression tests; Windows calls are simulated on Linux."""

import errno
import importlib.util
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def locks():
    from src import file_lock

    return file_lock


@pytest.fixture
def windows(locks, monkeypatch):
    calls = []

    def locking(fd, mode, count):
        calls.append((mode, count, os.lseek(fd, 0, os.SEEK_CUR)))

    fake = SimpleNamespace(LK_LOCK=1, LK_NBLCK=2, LK_UNLCK=3, locking=locking)
    monkeypatch.setattr(locks, "fcntl", None)
    monkeypatch.setattr(locks, "msvcrt", fake)
    return fake, calls


def _load_helper():
    spec = importlib.util.spec_from_file_location(
        "isolated_file_lock", Path(__file__).parents[1] / "src/file_lock.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_import_without_fcntl_uses_msvcrt(monkeypatch):
    fake = SimpleNamespace()
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    assert _load_helper().msvcrt is fake


def test_import_without_any_real_lock_fails_loudly(monkeypatch):
    monkeypatch.setitem(sys.modules, "fcntl", None)
    monkeypatch.setitem(sys.modules, "msvcrt", None)
    with pytest.raises(ImportError, match="real lock"):
        _load_helper()


@pytest.mark.parametrize("blocking", [False, True])
def test_posix_preserves_flock_modes(locks, monkeypatch, blocking):
    calls = []
    fake = SimpleNamespace(
        LOCK_EX=1, LOCK_NB=2, LOCK_UN=4, flock=lambda *args: calls.append(args)
    )
    monkeypatch.setattr(locks, "fcntl", fake)
    locks.lock_exclusive(42, blocking=blocking)
    locks.unlock(42)
    assert calls == [(42, 1 if blocking else 3), (42, 4)]


@pytest.mark.parametrize("blocking", [False, True])
def test_windows_locks_and_unlocks_same_first_byte(locks, windows, tmp_path, blocking):
    fake, calls = windows
    with (tmp_path / "lock").open("w+b") as stream:
        stream.write(b"abcdef")
        stream.flush()
        locks.lock_exclusive(stream.fileno(), blocking=blocking)
        stream.seek(5)
        locks.unlock(stream.fileno())
    assert calls == [(fake.LK_LOCK if blocking else fake.LK_NBLCK, 1, 0), (3, 1, 0)]


@pytest.mark.parametrize("code", [errno.EACCES, errno.EAGAIN, errno.EDEADLK])
def test_windows_blocking_retries_contention(
    locks, windows, monkeypatch, tmp_path, code
):
    fake, _ = windows
    attempts = []
    sleeps = []

    def locking(fd, mode, count):
        attempts.append(mode)
        if len(attempts) <= 2:
            raise OSError(code, "busy after CRT retries")

    monkeypatch.setattr(fake, "locking", locking)
    monkeypatch.setattr(locks.time, "sleep", sleeps.append)
    with (tmp_path / "lock").open("w+b") as stream:
        locks.lock_exclusive(stream.fileno())
    assert attempts == [fake.LK_LOCK] * 3
    assert len(sleeps) == 2


@pytest.mark.parametrize("blocking,code", [(False, errno.EACCES), (True, errno.EBADF)])
def test_windows_propagates_nonretryable_errors(
    locks, windows, monkeypatch, tmp_path, blocking, code
):
    fake, _ = windows

    def locking(*args):
        raise OSError(code, "failure")

    monkeypatch.setattr(fake, "locking", locking)
    with (tmp_path / "lock").open("w+b") as stream:
        with pytest.raises(OSError) as error:
            locks.lock_exclusive(stream.fileno(), blocking=blocking)
    assert error.value.errno == code


@pytest.mark.parametrize("consumer", ["vault", "quota", "workload"])
def test_consumers_use_windows_lock_and_release_on_body_error(
    locks, windows, monkeypatch, tmp_path, consumer
):
    fake, calls = windows
    if consumer == "vault":
        from src.vault_lock import writer_lock

        with pytest.raises(ValueError):
            with writer_lock(tmp_path):
                raise ValueError("body")
        mode = fake.LK_NBLCK
    elif consumer == "quota":
        from src.mi_orquestador.quota import QuotaGuard

        with pytest.raises(ValueError):
            with QuotaGuard(tmp_path / "quota.json")._locked():
                raise ValueError("body")
        mode = fake.LK_LOCK
    else:
        from src import workload_run

        monkeypatch.setattr(workload_run, "ROOT", tmp_path)
        monkeypatch.setattr(workload_run, "LOG", tmp_path / "events.jsonl")
        with pytest.raises(TypeError):
            workload_run.append_event({"bad": object()})
        mode = fake.LK_LOCK
    assert calls == [(mode, 1, 0), (fake.LK_UNLCK, 1, 0)]


def test_workload_append_without_posix_os_helpers(
    locks, windows, monkeypatch, tmp_path
):
    from src import workload_run

    monkeypatch.setattr(workload_run, "ROOT", tmp_path)
    monkeypatch.setattr(workload_run, "LOG", tmp_path / "events.jsonl")
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    monkeypatch.delattr(os, "fchmod", raising=False)
    workload_run.append_event({"ok": True})
    assert workload_run.LOG.read_text() == '{"ok": true}\n'


def test_windows_vault_contention_times_out(locks, windows, monkeypatch, tmp_path):
    from src.vault_lock import LockTimeout, writer_lock

    fake, _ = windows

    def locking(*args):
        raise OSError(errno.EACCES, "busy")

    monkeypatch.setattr(fake, "locking", locking)
    with pytest.raises(LockTimeout):
        with writer_lock(tmp_path, timeout=0):
            pytest.fail("must not enter while locked")


@pytest.mark.skipif(os.name != "posix", reason="simulates a symlink attack on Linux")
@pytest.mark.parametrize("during_open", [False, True])
@pytest.mark.parametrize("dangling", [False, True])
def test_workload_without_nofollow_rejects_symlink(
    locks, windows, monkeypatch, tmp_path, during_open, dangling
):
    from src import workload_run

    root = tmp_path / "core"
    root.mkdir()
    outside = tmp_path / "outside.jsonl"
    if not dangling:
        outside.write_text("untouched\n")
    log = root / "events.jsonl"
    monkeypatch.setattr(workload_run, "ROOT", root)
    monkeypatch.setattr(workload_run, "LOG", log)
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    if during_open:
        real_open = os.open

        def redirected_open(path, flags, mode):
            if not log.is_symlink():
                log.symlink_to(outside)
            return real_open(path, flags, mode)

        monkeypatch.setattr(os, "open", redirected_open)
    else:
        log.symlink_to(outside)

    with pytest.raises(OSError):
        workload_run.append_event({"must_not": "escape"})
    if dangling:
        assert not outside.exists()
    else:
        assert outside.read_text() == "untouched\n"
