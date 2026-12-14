"""Tests for the .claude-plugin/ manifest (B19/M4): every referenced path must
exist, or the plugin installs broken."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
PLUGIN_DIR = REPO_ROOT / ".claude-plugin"


def _load(name: str) -> dict:
    return json.loads((PLUGIN_DIR / name).read_text(encoding="utf-8"))


def test_plugin_manifest_is_valid_json():
    assert isinstance(_load("plugin.json"), dict)
    assert isinstance(_load("marketplace.json"), dict)


def test_plugin_manifest_names_the_plugin():
    assert _load("plugin.json")["name"] == "frankenbrain"


def test_every_referenced_agent_exists():
    manifest = _load("plugin.json")
    for agent in manifest["agents"]:
        assert (REPO_ROOT / agent).is_file(), f"missing agent: {agent}"


def test_referenced_skills_directory_exists():
    manifest = _load("plugin.json")
    for skills_dir in manifest["skills"]:
        assert (REPO_ROOT / skills_dir).is_dir(), f"missing skills dir: {skills_dir}"


def test_marketplace_points_at_the_plugin_source():
    marketplace = _load("marketplace.json")
    plugin = marketplace["plugins"][0]
    assert plugin["name"] == "frankenbrain"
    assert plugin["source"] == "./"
    assert (REPO_ROOT / plugin["source"]).is_dir()


# --- multi-harness adapters (docs/PLAN_MULTIHARNESS.md, A3/A4/B1) -----------

import os  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

from tests.hook_shell_support import bash_executable, shell_path

SESSION_START = REPO_ROOT / "hooks" / "session-start"


def _json(relative: str) -> dict:
    return json.loads((REPO_ROOT / relative).read_text(encoding="utf-8"))


def test_every_referenced_command_exists():
    for command in _load("plugin.json")["commands"]:
        assert (REPO_ROOT / command).is_file(), f"missing command: {command}"


def test_plugin_exposes_the_session_workflow_commands():
    names = {Path(c).stem for c in _load("plugin.json")["commands"]}
    assert {"resume", "checkpoint", "handoff"} <= names


def test_claude_hooks_run_the_shared_session_start():
    hooks = _json("hooks/hooks.json")["hooks"]
    command = hooks["SessionStart"][0]["hooks"][0]["command"]
    assert "${CLAUDE_PLUGIN_ROOT}/hooks/session-start" in command
    assert SESSION_START.is_file()


def test_claude_routes_each_submitted_prompt():
    hooks = _json("hooks/hooks.json")["hooks"]
    command = hooks["UserPromptSubmit"][0]["hooks"][0]["command"]
    assert "${CLAUDE_PLUGIN_ROOT}/hooks/workload-route" in command
    assert (REPO_ROOT / "hooks/workload-route").is_file()


def test_codex_manifest_ships_only_the_session_hook():
    """Codex already loads the live skills from ~/.agents/skills (skills_install);
    shipping them again in the plugin listed every skill twice."""
    manifest = _json(".codex-plugin/plugin.json")
    assert manifest["name"] == "frankenbrain"
    assert "skills" not in manifest
    hooks = _json(manifest["hooks"].removeprefix("./"))["hooks"]
    command = hooks["SessionStart"][0]["hooks"][0]["command"]
    assert "$PLUGIN_ROOT/hooks/codex_hook.py" in command
    assert command.endswith(" session-start")


def test_codex_hook_names_its_harness():
    """Codex also exports CLAUDE_PLUGIN_ROOT, so detection alone would say claude."""
    hooks = _json("hooks/codex-hooks.json")["hooks"]
    command = hooks["SessionStart"][0]["hooks"][0]["command"]
    assert command.endswith(" session-start")
    assert "FRANKENBRAIN_HARNESS=codex " not in command


def test_codex_marketplace_is_a_local_source():
    plugin = _json(".agents/plugins/marketplace.json")["plugins"][0]
    assert plugin["name"] == "frankenbrain"
    assert plugin["source"] == {"source": "local", "path": "./"}


def test_manifest_versions_agree():
    versions = {
        _load("plugin.json")["version"],
        _load("marketplace.json")["plugins"][0]["version"],
        _json(".codex-plugin/plugin.json")["version"],
        _json(".agents/plugins/marketplace.json")["plugins"][0]["version"],
    }
    assert len(versions) == 1


def _session_start(**env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            bash_executable(),
            "-c",
            'wsl.exe() { return 127; }; export -f wsl.exe; source "$1"',
            "test",
            shell_path(SESSION_START),
        ],
        env={
            **os.environ,
            "FRANKENBRAIN_CORE": REPO_ROOT.as_posix(),
            "FRANKENBRAIN_PYTHON": Path(sys.executable).as_posix(),
            **env,
        },
        text=True,
        capture_output=True,
        timeout=60,
    )


def test_session_start_emits_hook_json(tmp_path):
    (tmp_path / "00_System").mkdir()

    result = _session_start(CLAUDE_PLUGIN_ROOT=str(REPO_ROOT), VAULT_ROOT=str(tmp_path))

    payload = json.loads(result.stdout)
    context = payload["hookSpecificOutput"]["additionalContext"]
    assert result.returncode == 0
    assert payload["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "- Harness: claude" in context
    assert f"Vault: {tmp_path}" in context


def test_session_start_never_fails_the_session(tmp_path):
    result = _session_start(FRANKENBRAIN_PYTHON=str(tmp_path / "missing-python"))

    payload = json.loads(result.stdout)
    assert result.returncode == 0
    assert "unavailable" in payload["hookSpecificOutput"]["additionalContext"]


@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
def test_claude_validates_the_plugin():
    result = subprocess.run(
        ["claude", "plugin", "validate", str(REPO_ROOT)],
        text=True,
        capture_output=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _cached_copy(tmp_path: Path) -> Path:
    """A copy of the hook where a harness keeps installed plugins."""
    hooks = (
        tmp_path
        / "plugins"
        / "cache"
        / "frankenbrain"
        / "frankenbrain"
        / "0.1.0"
        / "hooks"
    )
    hooks.mkdir(parents=True)
    copy = hooks / "session-start"
    shutil.copy(SESSION_START, copy)
    shutil.copy(SESSION_START.with_name("native-python"), hooks / "native-python")
    return copy


def test_a_cached_plugin_copy_asks_for_the_live_core(tmp_path):
    copy = _cached_copy(tmp_path)
    env = {k: v for k, v in os.environ.items() if k != "FRANKENBRAIN_CORE"}
    env["XDG_CONFIG_HOME"] = (tmp_path / "empty-config").as_posix()

    result = subprocess.run(
        [bash_executable(), shell_path(copy)],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
    )

    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert result.returncode == 0
    assert "plugin cache" in context
    assert "frankenbrain/core" in context


def test_a_cached_plugin_copy_uses_the_core_it_is_given(tmp_path):
    copy = _cached_copy(tmp_path)
    (tmp_path / "vault" / "00_System").mkdir(parents=True)

    result = subprocess.run(
        [bash_executable(), shell_path(copy)],
        env={
            **os.environ,
            "FRANKENBRAIN_CORE": str(REPO_ROOT),
            "FRANKENBRAIN_PYTHON": Path(sys.executable).as_posix(),
            "VAULT_ROOT": str(tmp_path / "vault"),
        },
        text=True,
        capture_output=True,
        timeout=60,
    )

    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert f"Core: {REPO_ROOT}" in context
    assert f"Vault: {tmp_path / 'vault'}" in context


def test_a_cached_plugin_copy_reads_the_core_pointer(tmp_path):
    """Muse Code clears hook environments, so the pointer file must suffice."""
    copy = _cached_copy(tmp_path)
    config = tmp_path / "config"
    (config / "frankenbrain").mkdir(parents=True)
    (config / "frankenbrain" / "core").write_text(f"{REPO_ROOT}\n", encoding="utf-8")
    (tmp_path / "vault" / "00_System").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k != "FRANKENBRAIN_CORE"}
    env.update(
        XDG_CONFIG_HOME=config.as_posix(),
        VAULT_ROOT=str(tmp_path / "vault"),
        FRANKENBRAIN_PYTHON=Path(sys.executable).as_posix(),
    )

    result = subprocess.run(
        [bash_executable(), shell_path(copy)],
        env=env,
        text=True,
        capture_output=True,
        timeout=60,
    )

    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert f"Core: {REPO_ROOT}" in context


def test_session_start_reports_muse_under_its_claude_alias(tmp_path):
    (tmp_path / "00_System").mkdir()

    result = _session_start(
        MUSE_PLUGIN_ROOT=str(REPO_ROOT),
        CLAUDE_PLUGIN_ROOT=str(REPO_ROOT),
        VAULT_ROOT=str(tmp_path),
    )

    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "- Harness: muse" in context


@pytest.mark.skipif(
    shutil.which("codex") is None or not os.environ.get("FBK_LIVE_PLUGIN_TESTS"),
    reason="needs codex; copies the whole repo, so opt in with FBK_LIVE_PLUGIN_TESTS=1",
)
def test_codex_installs_the_plugin_into_an_isolated_home(tmp_path):
    env = {**os.environ, "CODEX_HOME": str(tmp_path / "codex-home")}
    (tmp_path / "codex-home").mkdir()
    for args in (
        ["codex", "plugin", "marketplace", "add", str(REPO_ROOT)],
        ["codex", "plugin", "add", "frankenbrain@frankenbrain"],
    ):
        result = subprocess.run(
            args, env=env, text=True, capture_output=True, timeout=600
        )
        assert result.returncode == 0, result.stdout + result.stderr

    cache = tmp_path / "codex-home" / "plugins" / "cache"
    assert any(cache.rglob("hooks/session-start"))


def test_cached_bootstrap_notice_escapes_windows_pointer_paths(tmp_path):
    copy = _cached_copy(tmp_path)
    env = dict(
        os.environ,
        FRANKENBRAIN_CORE="",
        FRANKENBRAIN_WSL_CORE="",
        XDG_CONFIG_HOME='C:\\Users\\Example "Name"\\config',
    )
    result = subprocess.run(
        [bash_executable(), shell_path(copy)],
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0
    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert 'C:\\Users\\Example "Name"\\config' in context
