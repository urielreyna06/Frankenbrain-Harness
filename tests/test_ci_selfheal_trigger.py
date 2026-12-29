"""The Stop hook's background self-heal launch is local and best effort."""

import importlib.util
import io
import json
import os
import subprocess
from pathlib import Path

import pytest

from src import ci_selfheal_trigger


def test_trigger_writes_redacted_log_and_launches_report(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("FBK_CI_SELFHEAL", "1")
    calls = []

    def fake_popen(argv, **kwargs):
        calls.append((argv, kwargs))
        return object()

    line = ci_selfheal_trigger.trigger(
        tmp_path,
        "session-1",
        "ghp_" + "a" * 40,
        "fp",
        fake_popen,
    )

    assert line.startswith("Issue: se está abriendo (ver ")
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[1:5] == ["-m", "src.ci_selfheal", "report", "--log-file"]
    assert argv[-2:] == ["--source", "stop"]
    log_file = Path(argv[5])
    assert log_file.parent == tmp_path / "ci-failures"
    assert "ghp_" not in log_file.read_text(encoding="utf-8")
    assert "[REDACTED]" in log_file.read_text(encoding="utf-8")
    assert str(log_file.with_suffix(".json")) in line
    assert kwargs["stdout"] is not None
    assert kwargs["stdin"] is not None


def test_trigger_dedupes_per_session_and_fingerprint(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("FBK_CI_SELFHEAL", "1")
    calls = []

    def fake_popen(argv, **kwargs):
        calls.append(argv)
        return object()

    first = ci_selfheal_trigger.trigger(tmp_path, "s1", "failure", "fp1", fake_popen)
    assert first
    assert (
        ci_selfheal_trigger.trigger(tmp_path, "s1", "failure", "fp1", fake_popen) == ""
    )
    assert ci_selfheal_trigger.trigger(tmp_path, "s1", "failure", "fp2", fake_popen)
    assert ci_selfheal_trigger.trigger(tmp_path, "s2", "failure", "fp1", fake_popen)
    assert len(calls) == 3


def test_trigger_can_be_disabled(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FBK_CI_SELFHEAL", "0")
    calls = []
    assert (
        ci_selfheal_trigger.trigger(tmp_path, "s1", "failure", "fp", calls.append) == ""
    )
    assert not calls
    assert not (tmp_path / "ci-failures").exists()


def test_trigger_ignores_unsafe_session_id(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FBK_CI_SELFHEAL", "1")
    calls = []
    assert (
        ci_selfheal_trigger.trigger(
            tmp_path, "../escape", "failure", "fp", calls.append
        )
        == ""
    )
    assert not calls
    assert not (tmp_path / "ci-failures").exists()


def test_trigger_ignores_spawn_error_and_allows_retry(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("FBK_CI_SELFHEAL", "1")

    def broken_popen(argv, **kwargs):
        raise OSError("unavailable")

    assert (
        ci_selfheal_trigger.trigger(tmp_path, "s1", "failure", "fp", broken_popen) == ""
    )
    calls = []

    def fake_popen(argv, **kwargs):
        calls.append(argv)
        return object()

    assert ci_selfheal_trigger.trigger(tmp_path, "s1", "failure", "fp", fake_popen)
    assert len(calls) == 1


def test_trigger_prunes_old_files(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FBK_CI_SELFHEAL", "1")
    directory = tmp_path / "ci-failures"
    directory.mkdir()
    for index in range(55):
        path = directory / f"old-{index:02}.log"
        path.write_text("old")
        path.touch()

    assert ci_selfheal_trigger.trigger(
        tmp_path, "s1", "failure", "fp", lambda *a, **k: object()
    )
    assert len(list(directory.iterdir())) == 50


@pytest.mark.skipif(os.name != "nt", reason="Windows process flags")
def test_windows_launch_retries_without_breakaway(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FBK_CI_SELFHEAL", "1")
    monkeypatch.setattr(ci_selfheal_trigger.os, "name", "nt")
    for name, value in (
        ("CREATE_BREAKAWAY_FROM_JOB", 0x01000000),
        ("CREATE_NO_WINDOW", 0x08000000),
    ):
        monkeypatch.setattr(ci_selfheal_trigger.subprocess, name, value, raising=False)
    flags = []

    def fake_popen(argv, **kwargs):
        flags.append(kwargs["creationflags"])
        if len(flags) == 1:
            raise OSError("breakaway denied")
        return object()

    assert ci_selfheal_trigger.trigger(tmp_path, "s1", "failure", "fp", fake_popen)
    assert flags[0] & 0x01000000
    assert flags[0] & 0x08000000
    assert flags[1] == flags[0] & ~0x01000000


def test_patched_stop_hook_uses_file_fingerprint_and_reports_issue(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    hook_path = Path(__file__).parents[1] / "hooks" / "ci_check.py"
    spec = importlib.util.spec_from_file_location(
        "fbk_ci_check_selfheal_test", hook_path
    )
    assert spec and spec.loader
    hook = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hook)
    if not hasattr(hook, "_selfheal_line"):
        pytest.skip("operator bundle has not patched the hook")

    monkeypatch.setenv("FBK_CI_SELFHEAL", "1")
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "src" / "x.py").write_text("value = 1\n")
    monkeypatch.setattr(
        hook,
        "_git",
        lambda *args: subprocess.CompletedProcess(args, 0, str(root).encode(), b""),
    )
    monkeypatch.setattr(hook, "is_trusted", lambda _: True)
    monkeypatch.setattr(hook, "_scope_track", lambda *args: None)
    monkeypatch.setattr(hook, "_changed_paths", lambda _: ("src/x.py",))
    monkeypatch.setattr(hook, "_scope_split", lambda root, paths, event: (paths, None))
    monkeypatch.setattr(hook, "_scope_state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(hook, "_scope_session", lambda event: "session-1")
    monkeypatch.setattr(hook, "_check_timeout", lambda: (60, None))
    monkeypatch.setattr(hook, "_browser_settings", lambda root: ())
    failures = iter((["failed in 1.0s"], ["failed in 2.0s"]))
    monkeypatch.setattr(hook, "check", lambda root, checks: next(failures))
    launches = []
    fingerprints = []

    def fake_selfheal(state_dir, session_id, log_text, fingerprint):
        fingerprints.append(fingerprint)
        return ci_selfheal_trigger.trigger(
            state_dir,
            session_id,
            log_text,
            fingerprint,
            lambda argv, **kwargs: launches.append(argv) or object(),
        )

    monkeypatch.setattr(hook, "_selfheal_line", fake_selfheal)
    outputs = []
    for _ in range(2):
        monkeypatch.setattr(
            hook.sys, "stdin", io.StringIO(json.dumps({"cwd": str(root)}))
        )
        hook.main()
        outputs.append(json.loads(capsys.readouterr().out))

    assert fingerprints[0] == fingerprints[1]
    assert len(launches) == 1
    assert "Issue: se está abriendo" in outputs[0]["reason"]
    assert "Issue:" not in outputs[1]["reason"]
