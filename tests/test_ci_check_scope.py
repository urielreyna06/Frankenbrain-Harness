"""ci_check session scoping. Skipped until the autonomy bundle patches the hook."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
from pathlib import Path

import pytest

HOOK_PATH = Path(__file__).parents[1] / "hooks" / "ci_check.py"
SPEC = importlib.util.spec_from_file_location("fbk_ci_check_scope", HOOK_PATH)
assert SPEC and SPEC.loader
ci_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci_check)

pytestmark = pytest.mark.skipif(
    not hasattr(ci_check, "_scope_split"), reason="ci_check not patched yet"
)


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    trust = tmp_path / "trusted"
    trust.write_text(f"{root.resolve()}\n")
    monkeypatch.setattr(ci_check, "TRUST_FILE", trust)
    monkeypatch.setenv("FBK_STATE_DIR", str(tmp_path / "state"))
    calls = []
    monkeypatch.setattr(
        ci_check, "check", lambda r, checks: calls.append(checks.python_paths) or []
    )
    return root, calls, monkeypatch


def _fire(monkeypatch, root: Path, capsys, **event) -> str:
    payload = {"cwd": str(root), "hook_event_name": "Stop", **event}
    monkeypatch.setattr(ci_check.sys, "stdin", io.StringIO(json.dumps(payload)))
    ci_check.main()
    return capsys.readouterr().out


def test_untouched_untracked_file_is_foreign_and_does_not_block(env, capsys):
    root, calls, monkeypatch = env
    (root / "theirs.py").write_text("x=1\n")
    out = _fire(monkeypatch, root, capsys, session_id="s1")
    assert calls == []
    message = json.loads(out)["systemMessage"]
    assert "Archivos ajenos" in message and "theirs.py" in message


def test_file_written_by_this_session_is_checked(env, capsys):
    root, calls, monkeypatch = env
    (root / "mine.py").write_text("x = 1\n")
    (root / "theirs.py").write_text("x=1\n")
    _fire(
        monkeypatch,
        root,
        capsys,
        session_id="s1",
        hook_event_name="PostToolUse",
        tool_name="Write",
        tool_input={"file_path": str(root / "mine.py")},
        tool_response={},
    )
    out = _fire(monkeypatch, root, capsys, session_id="s1")
    assert calls == [("mine.py",)]
    assert "theirs.py" in out


def test_other_session_does_not_inherit_touched_files(env, capsys):
    root, calls, monkeypatch = env
    (root / "mine.py").write_text("x = 1\n")
    _fire(
        monkeypatch,
        root,
        capsys,
        session_id="s1",
        hook_event_name="PostToolUse",
        tool_name="Edit",
        tool_input={"file_path": "mine.py"},
    )
    _fire(monkeypatch, root, capsys, session_id="s2")
    assert calls == []


def test_without_session_id_everything_is_own(env, capsys):
    root, calls, monkeypatch = env
    (root / "theirs.py").write_text("x=1\n")
    _fire(monkeypatch, root, capsys)
    assert calls == [("theirs.py",)]


def test_scope_failure_falls_back_to_all_own(env, capsys):
    root, calls, monkeypatch = env
    (root / "theirs.py").write_text("x=1\n")

    def boom():
        raise RuntimeError("no ci_scope")

    monkeypatch.setattr(ci_check, "_scope_module", boom)
    _fire(monkeypatch, root, capsys, session_id="s1")
    assert calls == [("theirs.py",)]
