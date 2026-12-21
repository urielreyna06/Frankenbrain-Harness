"""Issue #16: a pytest timeout in ci_check is a warning, not a blocking failure.

Skipped while hooks/ci_check.py is not patched by
.frankenbrain/patches/fix-16-ci-timeout.py.
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
from pathlib import Path

import pytest

HOOK_PATH = Path(__file__).parents[1] / "hooks" / "ci_check.py"
SPEC = importlib.util.spec_from_file_location("fbk_ci_check_timeout", HOOK_PATH)
assert SPEC and SPEC.loader
ci_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci_check)

_IS_PATCHED = (
    hasattr(ci_check, "_TimeoutMessage")
    and hasattr(ci_check, "CheckResult")
    and getattr(ci_check, "PYTEST_TIMEOUT_SECONDS", None) == 120
)
pytestmark = pytest.mark.skipif(
    not _IS_PATCHED,
    reason="ci_check not patched yet (run .frankenbrain/patches/fix-16-ci-timeout.py)",
)

WARNING = (
    "pytest excedio 120 s; resultado no verificado: " "corre la suite fuera del hook"
)
CHECKS = ci_check.Checks(("src/x.py",), ("tests/test_x.py",), False)


def _fake_run_factory(pytest_mode: str, black_returncode: int = 0):
    def fake_run(argv, **kwargs):
        if Path(argv[0]).stem == "pytest":
            if pytest_mode == "timeout":
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            if pytest_mode == "black-timeout":
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 1, "", "1 failed")
        if pytest_mode == "black-timeout" and Path(argv[0]).stem == "black":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, black_returncode, "", "")

    return fake_run


def _prepare(monkeypatch, pytest_mode: str, black_returncode: int = 0) -> None:
    monkeypatch.delenv("FBK_CI_TIMEOUT", raising=False)
    monkeypatch.setattr(
        ci_check, "_tool", lambda root, name: f"/bin/{name}", raising=False
    )
    monkeypatch.setattr(
        ci_check.subprocess, "run", _fake_run_factory(pytest_mode, black_returncode)
    )


def test_pytest_timeout_is_warning_not_failure(tmp_path: Path, monkeypatch) -> None:
    _prepare(monkeypatch, "timeout")

    result = ci_check.check(tmp_path, CHECKS)

    assert list(result) == []
    assert result.warnings == (WARNING,)


def test_real_pytest_failure_still_blocks(tmp_path: Path, monkeypatch) -> None:
    _prepare(monkeypatch, "fail")

    result = ci_check.check(tmp_path, CHECKS)

    assert len(result) == 1
    assert "failed (1)" in result[0]
    assert result.warnings == ()


def test_black_failure_still_blocks_when_pytest_times_out(
    tmp_path: Path, monkeypatch
) -> None:
    _prepare(monkeypatch, "timeout", black_returncode=1)

    result = ci_check.check(tmp_path, CHECKS)

    assert len(result) == 1
    assert "black" in result[0]
    assert result.warnings == (WARNING,)


def test_black_timeout_still_blocks(tmp_path: Path, monkeypatch) -> None:
    _prepare(monkeypatch, "black-timeout")

    result = ci_check.check(tmp_path, CHECKS)

    assert len(result) == 1
    assert "timed out" in result[0]
    assert result.warnings == ()


def test_pytest_timeout_floor_is_120s(tmp_path: Path, monkeypatch) -> None:
    timeouts = []

    def fake_run(argv, **kwargs):
        timeouts.append(kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(ci_check.subprocess, "run", fake_run)
    monkeypatch.delenv("FBK_CI_TIMEOUT", raising=False)

    ci_check._run(tmp_path, ["/bin/pytest", "-q"])
    ci_check._run(tmp_path, ["true"])
    assert timeouts == [120, 60]

    monkeypatch.setenv("FBK_CI_TIMEOUT", "180")
    ci_check._run(tmp_path, ["/bin/pytest", "-q"])
    assert timeouts[-1] == 180

    monkeypatch.setenv("FBK_CI_TIMEOUT", "30")
    ci_check._run(tmp_path, ["/bin/pytest", "-q"])
    assert timeouts[-1] == 120


def test_main_reports_pytest_timeout_as_system_message(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    trust_file = tmp_path.parent / f"{tmp_path.name}-trusted-repos"
    trust_file.write_text(f"# trusted\n{tmp_path.resolve()}\n")
    monkeypatch.setattr(ci_check, "TRUST_FILE", trust_file)
    (tmp_path / "app.js").write_text("const app = 1;\n")
    monkeypatch.setattr(
        ci_check, "check", lambda root, checks: ci_check.CheckResult([], [WARNING])
    )
    event = {"cwd": str(tmp_path), "hook_event_name": "Stop"}
    monkeypatch.setattr(ci_check.sys, "stdin", io.StringIO(json.dumps(event)))

    ci_check.main()

    out = json.loads(capsys.readouterr().out)
    assert out.get("decision") != "block"
    assert WARNING in out["systemMessage"]
    assert not (tmp_path / ".frankenbrain" / "ci-hook-state.json").exists()


def test_main_accepts_plain_list_from_check(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    # A pre-patch check() (or a monkeypatch) returning a plain list must not
    # break main(): warnings default to ().
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    trust_file = tmp_path.parent / f"{tmp_path.name}-trusted-repos"
    trust_file.write_text(f"# trusted\n{tmp_path.resolve()}\n")
    monkeypatch.setattr(ci_check, "TRUST_FILE", trust_file)
    (tmp_path / "app.js").write_text("const app = 1;\n")
    monkeypatch.setattr(ci_check, "check", lambda root, checks: [])
    event = {"cwd": str(tmp_path), "hook_event_name": "Stop"}
    monkeypatch.setattr(ci_check.sys, "stdin", io.StringIO(json.dumps(event)))

    ci_check.main()

    out = json.loads(capsys.readouterr().out)
    assert out.get("decision") != "block"
