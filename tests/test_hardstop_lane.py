"""Contract tests for lane write destinations and major file classes."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src import hardstop
from src.hardstop import decide, load_policy

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "config/hardstop-policy.json"
FIXTURES = ROOT / "tests/fixtures/hardstop"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


def run_hook(harness, payload, mode=None, cwd=ROOT):
    env = dict(os.environ)
    env.pop("FBK_LANE_MODE", None)
    if mode:
        env["FBK_LANE_MODE"] = mode
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-m", "src.hardstop", "--harness", harness],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
    )


def test_load_policy_returns_allowed_write_roots(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("FBK_LANE_SCRATCH", str(tmp_path / "scratch"))
    path = tmp_path / "policy.json"
    path.write_text(
        json.dumps({"rules": [], "allowed_write_roots": ["~/x", "$FBK_LANE_SCRATCH"]})
    )
    policy = load_policy(path)
    assert policy.rules == ()
    assert tuple(Path(root) for root in policy.allowed_write_roots) == (
        tmp_path / "home/x",
        tmp_path / "scratch",
    )


@pytest.mark.parametrize("value", ["/tmp", ["/tmp", 3], [None]])
def test_load_policy_rejects_non_string_allowed_write_roots(tmp_path, value):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"rules": [], "allowed_write_roots": value}))
    with pytest.raises(ValueError, match="allowed_write_roots"):
        load_policy(path)


def test_file_class_rule_requires_globs(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(
        json.dumps(
            {
                "rules": [
                    {
                        "id": "x",
                        "class": "major",
                        "tools": ["Write"],
                        "matcher": {"kind": "file-class"},
                        "reason": "why",
                        "alternative": "instead",
                    }
                ]
            }
        )
    )
    with pytest.raises(ValueError, match="globs"):
        load_policy(path)


def test_shipped_policy_has_outside_root_file_class_and_allowlist(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("FBK_LANE_SCRATCH", str(tmp_path / "scratch"))
    policy = load_policy(POLICY)
    assert {rule["matcher"]["kind"] for rule in policy} >= {
        "outside-root",
        "file-class",
    }
    assert policy.allowed_write_roots == (
        "/dev/null",
        "/dev/stdout",
        "/dev/stderr",
        str(tmp_path / "scratch"),
    )


def test_extract_write_destinations_cp_mv_install_dest_only(tmp_path):
    for command in (
        "cp /outside/x inside",
        "mv /outside/x inside",
        "install /outside/x inside",
    ):
        destinations = hardstop.extract_write_destinations(
            "Bash", {"command": command, "cwd": str(tmp_path)}
        )
        assert [item.path for item in destinations] == ["inside"]
    destinations = hardstop.extract_write_destinations(
        "Bash", {"command": "cp -t inside /outside/x", "cwd": str(tmp_path)}
    )
    assert [item.path for item in destinations] == ["inside"]


def test_extract_write_destinations_multiedit_file_path(tmp_path):
    destinations = hardstop.extract_write_destinations(
        "MultiEdit",
        {"file_path": "a", "edits": [{"file_path": "b"}], "cwd": str(tmp_path)},
    )
    assert {item.path for item in destinations} == {"a", "b"}


def test_extract_write_destinations_apply_patch_move_to(tmp_path):
    destinations = hardstop.extract_write_destinations(
        "apply_patch",
        {
            "command": "*** Begin Patch\n*** Update File: a\n*** Move to: b\n*** End Patch",
            "cwd": str(tmp_path),
        },
    )
    assert {item.path for item in destinations} == {"a", "b"}


def test_effective_cwd_follows_cd_and_pushd(tmp_path):
    destinations = hardstop.extract_write_destinations(
        "Bash",
        {"command": "cd sub; touch a; pushd next; touch b", "cwd": str(tmp_path)},
    )
    assert [(item.path, item.cwd) for item in destinations] == [
        ("a", tmp_path / "sub"),
        ("b", tmp_path / "sub/next"),
    ]


@pytest.mark.parametrize("target", ["$X", "-", "$(pwd)"])
def test_effective_cwd_variable_cd_is_ambiguous(tmp_path, target):
    destinations = hardstop.extract_write_destinations(
        "Bash", {"command": f"cd {target}; touch a", "cwd": str(tmp_path)}
    )
    assert destinations[0].cwd is None


def test_expand_tilde_home_unresolved_var_ambiguous(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert hardstop.resolve_write_path("~/x", tmp_path) == tmp_path / "x"
    assert hardstop.resolve_write_path("$HOME/x", tmp_path) == tmp_path / "x"
    assert hardstop.resolve_write_path("$OTHER/x", tmp_path) is None


def lane_verdict(monkeypatch, tmp_path, tool, tool_input, mode="attended", root=True):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("FBK_LANE_SCRATCH", str(tmp_path / "scratch"))
    if root:
        monkeypatch.setenv("FBK_LANE_ROOT", str(tmp_path / "lane"))
    else:
        monkeypatch.delenv("FBK_LANE_ROOT", raising=False)
    return decide(
        tool, {"cwd": str(tmp_path / "lane"), **tool_input}, load_policy(POLICY), mode
    )


def test_outside_root_asks_attended_denies_unattended(tmp_path, monkeypatch):
    for mode, action in (("attended", "ask"), ("unattended", "deny")):
        assert (
            lane_verdict(
                monkeypatch,
                tmp_path,
                "Write",
                {"file_path": str(tmp_path / "other/x")},
                mode,
            ).action
            == action
        )
        assert (
            lane_verdict(
                monkeypatch, tmp_path, "Write", {"file_path": "src/x.py"}, mode
            ).action
            == "allow"
        )


def test_no_root_attended_regression_unattended_denies(tmp_path, monkeypatch):
    assert (
        lane_verdict(
            monkeypatch, tmp_path, "Write", {"file_path": "~/x"}, root=False
        ).action
        == "allow"
    )
    assert (
        lane_verdict(
            monkeypatch,
            tmp_path,
            "Write",
            {"file_path": "~/x"},
            "unattended",
            root=False,
        ).action
        == "deny"
    )


@pytest.mark.parametrize("target", ["/dev/null", "/dev/stdout", "/dev/stderr"])
def test_allowlist_dev_null_stdout_stderr_before_resolve(tmp_path, monkeypatch, target):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Write", {"file_path": target}).action
        == "allow"
    )


def test_allowlist_scratch_ok_tmpx_matched(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch/x"
    assert (
        lane_verdict(monkeypatch, tmp_path, "Write", {"file_path": str(scratch)}).action
        == "allow"
    )
    assert (
        lane_verdict(monkeypatch, tmp_path, "Write", {"file_path": "/tmpx/x"}).rule_id
        == "outside-root"
    )


@pytest.mark.parametrize("path", ["link/x", "../x"])
def test_symlink_and_dotdot_escape_matched(tmp_path, monkeypatch, path):
    lane = tmp_path / "lane"
    lane.mkdir()
    if path.startswith("link/"):
        try:
            (lane / "link").symlink_to(tmp_path, target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                pytest.skip("Windows requires Developer Mode or symlink privilege")
            raise
    assert (
        lane_verdict(monkeypatch, tmp_path, "Write", {"file_path": path}).rule_id
        == "outside-root"
    )


@pytest.mark.parametrize("command", ["echo x > /etc/x", "tee ~/x", "cp a ~/x"])
def test_redirections_tee_cp_outside_matched(tmp_path, monkeypatch, command):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Bash", {"command": command}).rule_id
        == "outside-root"
    )


@pytest.mark.parametrize("command", ["echo x > /dev/null", "echo x 2> /dev/stderr"])
def test_redirections_dev_allowed(tmp_path, monkeypatch, command):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Bash", {"command": command}).action
        == "allow"
    )


def test_file_class_manifests_match_src_allowed(tmp_path, monkeypatch):
    for path in (
        "pyproject.toml",
        "uv.lock",
        ".github/workflows/ci.yml",
        "Dockerfile.dev",
        "Cargo.toml",
        "go.mod",
        "config/app.json",
    ):
        assert (
            lane_verdict(monkeypatch, tmp_path, "Write", {"file_path": path}).rule_id
            == "file-class"
        )
    assert (
        lane_verdict(
            monkeypatch, tmp_path, "Bash", {"command": "mv x pyproject.toml"}
        ).rule_id
        == "file-class"
    )
    patch = "*** Begin Patch\n*** Update File: x\n*** Move to: pyproject.toml\n*** End Patch"
    assert (
        lane_verdict(monkeypatch, tmp_path, "apply_patch", {"command": patch}).rule_id
        == "file-class"
    )
    assert (
        lane_verdict(monkeypatch, tmp_path, "Write", {"file_path": "src/x.py"}).action
        == "allow"
    )
    assert (
        lane_verdict(
            monkeypatch,
            tmp_path,
            "Write",
            {"file_path": "config/app.json", "cwd": str(tmp_path / "lane/sub")},
        ).action
        == "allow"
    )


def test_cp_external_source_internal_dest_not_matched(tmp_path, monkeypatch):
    assert (
        lane_verdict(
            monkeypatch, tmp_path, "Bash", {"command": "cp /outside/x ./inside"}
        ).action
        == "allow"
    )


def test_cd_then_relative_outside_matched(tmp_path, monkeypatch):
    assert (
        lane_verdict(
            monkeypatch, tmp_path, "Bash", {"command": "cd /etc; echo x > archivo"}
        ).rule_id
        == "outside-root"
    )


@pytest.mark.parametrize("command", ["echo x > $FOO/a", "cd $X; touch a"])
def test_ambiguous_dest_asks_attended_denies_unattended(tmp_path, monkeypatch, command):
    for mode, action in (("attended", "ask"), ("unattended", "deny")):
        assert (
            lane_verdict(
                monkeypatch, tmp_path, "Bash", {"command": command}, mode
            ).action
            == action
        )


def test_claude_adapter_write_outside_asks(tmp_path, monkeypatch):
    monkeypatch.setenv("FBK_LANE_ROOT", str(tmp_path / "lane"))
    result = run_hook("claude", fixture("claude_write_outside.json"), "attended")
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["permissionDecision"] == "ask"
    assert "Alternative:" in output["permissionDecisionReason"]


def test_claude_adapter_multiedit_outside_asks(tmp_path, monkeypatch):
    monkeypatch.setenv("FBK_LANE_ROOT", str(tmp_path / "lane"))
    result = run_hook("claude", fixture("claude_multiedit_outside.json"), "attended")
    assert (
        json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
    )


def test_codex_adapter_apply_patch_move_to_denies(tmp_path, monkeypatch):
    monkeypatch.setenv("FBK_LANE_ROOT", str(tmp_path / "lane"))
    result = run_hook("codex", fixture("codex_apply_patch_move.json"), "attended")
    output = json.loads(result.stdout)
    assert output["permissionDecision"] == "deny"
    assert "Alternative:" in output["permissionDecisionReason"]


def test_codex_adapter_apply_patch_inside_allows(tmp_path, monkeypatch):
    monkeypatch.setenv("FBK_LANE_ROOT", str(tmp_path / "lane"))
    payload = {
        "tool_name": "apply_patch",
        "cwd": str(tmp_path / "lane"),
        "tool_input": {
            "command": "*** Begin Patch\n*** Add File: src/x.py\n+x\n*** End Patch"
        },
    }
    result = run_hook("codex", payload, "attended")
    assert result.returncode == 0 and not result.stdout


def test_cp_long_target_directory_outside_matched(tmp_path, monkeypatch):
    verdict = lane_verdict(
        monkeypatch,
        tmp_path,
        "Bash",
        {"command": "cp --target-directory=/etc src/x"},
    )
    assert verdict.rule_id == "outside-root"


@pytest.mark.parametrize(
    "command",
    ["tar --extract --file a.tar --directory=/etc", "unzip a.zip -d/etc"],
)
def test_archive_destination_outside_matched(tmp_path, monkeypatch, command):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Bash", {"command": command}).rule_id
        == "outside-root"
    )


@pytest.mark.parametrize(
    "command",
    ["echo x > /dev/null 2>&1", "echo x 2>&1 | tail", "echo x >&2", "echo x 1>&2"],
)
def test_descriptor_duplication_is_not_ambiguous(tmp_path, monkeypatch, command):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Bash", {"command": command}).action
        == "allow"
    )


@pytest.mark.parametrize(
    "command", ["echo x &> /etc/x", "echo x >& /etc/x", "echo x 1>/etc/x"]
)
def test_output_redirections_remain_write_destinations(tmp_path, monkeypatch, command):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Bash", {"command": command}).rule_id
        == "outside-root"
    )


@pytest.mark.parametrize("command", ["mkdir /etc/a /etc/b", "sponge /etc/x"])
def test_additional_writers_outside_root(tmp_path, monkeypatch, command):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Bash", {"command": command}).rule_id
        == "outside-root"
    )


@pytest.mark.parametrize("command", ["tar -xCf /etc a.tar", "tar xCf /etc a.tar"])
def test_tar_combined_C_is_not_allowed(tmp_path, monkeypatch, command):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Bash", {"command": command}).action
        == "ask"
    )


def test_popd_makes_following_relative_write_ambiguous(tmp_path, monkeypatch):
    assert (
        lane_verdict(
            monkeypatch, tmp_path, "Bash", {"command": "cd sub; popd; touch x"}
        ).rule_id
        == "outside-root"
    )


def test_scratch_variable_expands_only_when_defined(tmp_path, monkeypatch):
    for prefix in ("$FBK_LANE_SCRATCH", "${FBK_LANE_SCRATCH}"):
        assert (
            lane_verdict(
                monkeypatch, tmp_path, "Write", {"file_path": prefix + "/x"}
            ).action
            == "allow"
        )
        monkeypatch.delenv("FBK_LANE_SCRATCH")
        assert (
            decide(
                "Write",
                {"file_path": prefix + "/x", "cwd": str(tmp_path / "lane")},
                load_policy(POLICY),
                "attended",
            ).rule_id
            == "outside-root"
        )
        monkeypatch.setenv("FBK_LANE_SCRATCH", str(tmp_path / "scratch"))


def test_missing_cwd_uses_lane_root_and_unknown_root_is_ambiguous(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("FBK_LANE_ROOT", str(tmp_path / "lane"))
    assert (
        hardstop.extract_write_destinations("Write", {"file_path": "../outside/x"})[
            0
        ].cwd
        == tmp_path / "lane"
    )
    assert (
        decide(
            "Write", {"file_path": "../outside/x"}, load_policy(POLICY), "attended"
        ).rule_id
        == "outside-root"
    )
    monkeypatch.delenv("FBK_LANE_ROOT")
    assert (
        hardstop.extract_write_destinations("Write", {"file_path": "relative/x"})[0].cwd
        is None
    )
    assert (
        decide(
            "Write", {"file_path": "relative/x"}, load_policy(POLICY), "unattended"
        ).action
        == "deny"
    )


@pytest.mark.parametrize(
    "path",
    [
        "sub/package.json",
        "sub/pyproject.toml",
        "sub/a.lock",
        "sub/Dockerfile.dev",
        "sub/Cargo.toml",
        "sub/go.mod",
        "sub/requirements-dev.txt",
    ],
)
def test_file_class_basename_globs_match_subdirectories(tmp_path, monkeypatch, path):
    assert (
        lane_verdict(monkeypatch, tmp_path, "Write", {"file_path": path}).rule_id
        == "file-class"
    )


def test_file_class_ambiguous_destination_matches(tmp_path, monkeypatch):
    assert (
        lane_verdict(
            monkeypatch,
            tmp_path,
            "Write",
            {"file_path": "$UNKNOWN/pyproject.toml"},
            root=False,
        ).rule_id
        == "file-class"
    )


def test_file_class_slash_globs_are_lane_root_relative(tmp_path, monkeypatch):
    assert (
        lane_verdict(
            monkeypatch, tmp_path, "Write", {"file_path": "config/app.json"}
        ).rule_id
        == "file-class"
    )
    assert (
        lane_verdict(
            monkeypatch, tmp_path, "Write", {"file_path": "sub/config/app.json"}
        ).action
        == "allow"
    )
    assert (
        lane_verdict(
            monkeypatch,
            tmp_path,
            "Write",
            {"file_path": "config/app.json", "cwd": str(tmp_path / "lane/sub")},
        ).action
        == "allow"
    )


def test_unknown_apply_patch_header_is_ambiguous(tmp_path, monkeypatch):
    patch = "*** Begin Patch\n*** Rename to: src/x.py\n*** End Patch"
    assert (
        lane_verdict(monkeypatch, tmp_path, "apply_patch", {"command": patch}).action
        == "ask"
    )


def test_load_policy_rejects_relative_root_and_drops_undefined_variable(
    tmp_path, monkeypatch
):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"rules": [], "allowed_write_roots": ["relative"]}))
    with pytest.raises(ValueError, match="allowed_write_roots"):
        load_policy(path)
    monkeypatch.delenv("UNDEFINED_ROOT", raising=False)
    path.write_text(
        json.dumps({"rules": [], "allowed_write_roots": ["$UNDEFINED_ROOT"]})
    )
    assert load_policy(path).allowed_write_roots == ()


def test_claude_relative_write_without_cwd_uses_lane_root(tmp_path, monkeypatch):
    monkeypatch.setenv("FBK_LANE_ROOT", str(tmp_path / "lane"))
    sub = tmp_path / "lane/sub"
    sub.mkdir(parents=True)
    result = run_hook(
        "claude", fixture("claude_write_relative_no_cwd.json"), "attended", cwd=sub
    )
    assert (
        json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"
    )
