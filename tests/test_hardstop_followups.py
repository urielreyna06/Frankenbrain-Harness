"""Hard stop follow-ups D053 (copy sources) and D056 (record location)."""

import io
import json
import sys
from pathlib import Path

import pytest

from src import hardstop


@pytest.fixture(autouse=True)
def _no_lane(monkeypatch):
    for name in ("FBK_LANE_ROOT", "FBK_LANE_SCRATCH", "FBK_LANE_MODE"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "command",
    ["cp .git/HEAD /tmp/head", "mv hooks/old.sh /tmp/old.sh", "cp -t /tmp .git/config"],
)
def test_protected_source_with_free_destination_is_allowed(tmp_path, command):
    """D053: reading from .git or hooks/ is not a write to them."""
    policy = hardstop.load_policy(hardstop.POLICY_PATH)
    verdict = hardstop.decide(
        "Bash", {"command": command, "cwd": str(tmp_path)}, policy, "attended"
    )
    assert verdict.action == "allow", verdict


@pytest.mark.parametrize(
    "command", ["cp x .git/hooks/pre-commit", "mv a hooks/hardstop", "cp -t .git a"]
)
def test_protected_destination_still_asks(tmp_path, command):
    policy = hardstop.load_policy(hardstop.POLICY_PATH)
    verdict = hardstop.decide(
        "Bash", {"command": command, "cwd": str(tmp_path)}, policy, "attended"
    )
    assert (verdict.action, verdict.rule_id) == ("ask", "protected-write")


def test_denied_request_is_recorded_under_the_core_not_the_cwd(
    tmp_path, monkeypatch, capsys
):
    """D056: a deny raised in another project must not write into that repo."""
    project, core = tmp_path / "project", tmp_path / "core"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(hardstop, "CORE_ROOT", core)
    payload = {"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    assert hardstop.main(["--harness", "codex"]) == 0
    assert json.loads(capsys.readouterr().out)["permissionDecision"] == "deny"
    assert not (project / ".frankenbrain").exists()
    assert len(list((core / ".frankenbrain/approval-requests").iterdir())) == 1
