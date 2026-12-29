"""Focused contract tests for the automatic CI Stop hook."""

from __future__ import annotations

import importlib.util
import types
from pathlib import Path

from tests.hook_shell_support import bash_executable, shell_path

HOOK_PATH = Path(__file__).parents[1] / "hooks" / "ci_check.py"
SPEC = importlib.util.spec_from_file_location("fbk_ci_check", HOOK_PATH)
assert SPEC and SPEC.loader
ci_check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci_check)


def test_classify_python_source_and_matching_test(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "widget.py").write_text("value = 1\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_widget.py").write_text("def test_ok(): pass\n")

    checks = ci_check.classify(tmp_path, ("src/widget.py",))

    assert checks.python_paths == ("src/widget.py",)
    assert checks.tests == ("tests/test_widget.py",)
    assert not checks.browser


def test_frontend_path_enables_browser_check(tmp_path: Path) -> None:
    (tmp_path / "src" / "api").mkdir(parents=True)
    (tmp_path / "src" / "api" / "routes.py").write_text("value = 1\n")
    checks = ci_check.classify(tmp_path, ("web/src/App.tsx", "src/api/routes.py"))
    assert checks.browser
    assert checks.python_paths == ("src/api/routes.py",)


def test_web_route_module_alone_enables_browser_check(tmp_path: Path) -> None:
    (tmp_path / "src" / "api").mkdir(parents=True)
    (tmp_path / "src" / "api" / "routes.py").write_text("value = 1\n")

    checks = ci_check.classify(tmp_path, ("src/api/routes.py",))

    assert checks.browser


def test_missing_python_check_tools_are_reported(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "widget.py").write_text("value = 1\n")
    monkeypatch.setattr(ci_check.shutil, "which", lambda _: None)
    monkeypatch.setattr(ci_check.sys, "executable", str(tmp_path / "bare" / "python"))

    failures = ci_check.check(tmp_path, ci_check.Checks(("src/widget.py",), (), False))

    assert failures
    assert "Black" in " ".join(failures)


def test_tools_next_to_sys_executable_beat_path_without_repo_venv(
    tmp_path: Path, monkeypatch
) -> None:
    scripts = tmp_path / "env" / "Scripts"
    scripts.mkdir(parents=True)
    suffix = ".exe" if ci_check.os.name == "nt" else ""
    for tool in ("black", "pytest"):
        (scripts / f"{tool}{suffix}").write_text("")
    monkeypatch.setattr(ci_check.sys, "executable", str(scripts / f"python{suffix}"))
    monkeypatch.setattr(ci_check.shutil, "which", lambda name: f"/path/{name}")
    commands = []
    monkeypatch.setattr(
        ci_check, "_run", lambda root, command: commands.append(command) or None
    )

    repo = tmp_path / "repo"
    repo.mkdir()
    ci_check.check(repo, ci_check.Checks(("a.py",), ("tests/test_a.py",), False))

    assert [Path(c[0]).stem for c in commands] == ["black", "pytest"]
    assert all(Path(c[0]).parent == scripts for c in commands)


def test_repo_venv_tools_still_beat_sys_executable(tmp_path: Path, monkeypatch) -> None:
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "black").write_text("")
    scripts = tmp_path / "env"
    scripts.mkdir()
    (scripts / "black").write_text("")
    (scripts / "black.exe").write_text("")
    monkeypatch.setattr(ci_check, "os", types.SimpleNamespace(name="posix"))
    monkeypatch.setattr(ci_check.sys, "executable", str(scripts / "python"))
    commands = []
    monkeypatch.setattr(
        ci_check, "_run", lambda root, command: commands.append(command) or None
    )

    ci_check.check(tmp_path, ci_check.Checks(("a.py",), (), False))

    assert commands[0][0] == str(venv_bin / "black")


def test_windows_skips_linux_repo_venv_shim(tmp_path: Path, monkeypatch) -> None:
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "black").write_text("")
    scripts = tmp_path / "env"
    scripts.mkdir()
    (scripts / "black.exe").write_text("")
    monkeypatch.setattr(ci_check, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(ci_check.sys, "executable", str(scripts / "python.exe"))

    assert ci_check._tool(tmp_path, "black") == str(scripts / "black.exe")


def test_docs_and_vault_changes_do_not_trigger_ci(tmp_path: Path) -> None:
    checks = ci_check.classify(tmp_path, ("docs/GUIDE.md", "vault/00_System/x.md"))
    assert not checks.python_paths
    assert not checks.tests
    assert not checks.browser


def test_hook_manifests_preserve_session_start_and_add_stop() -> None:
    import json

    root = HOOK_PATH.parents[1]
    for name in ("hooks.json", "codex-hooks.json"):
        hooks = json.loads((root / "hooks" / name).read_text())["hooks"]
        assert "SessionStart" in hooks
        assert "Stop" in hooks
        command = hooks["Stop"][0]["hooks"][0]["command"]
        assert "ci-check" in command
        assert hooks["PostToolUse"][0]["matcher"] == "Bash"


def test_only_web_build_commands_trigger_post_build_browser() -> None:
    assert ci_check.is_web_build("npm run build")
    assert ci_check.is_web_build("pnpm build")
    assert not ci_check.is_web_build("npm test")
    assert not ci_check.is_web_build("echo npm run build")


def test_stop_hook_does_not_repeat_on_continuation(tmp_path: Path) -> None:
    import json
    import subprocess

    result = subprocess.run(
        [bash_executable(), shell_path(HOOK_PATH.with_name("ci-check"))],
        input=json.dumps({"cwd": str(tmp_path), "stop_hook_active": True}),
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {}


def test_stop_hook_ignores_invalid_event_shape() -> None:
    import json
    import subprocess

    result = subprocess.run(
        [bash_executable(), shell_path(HOOK_PATH.with_name("ci-check"))],
        input="[]",
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {}


def _stop_event(monkeypatch, root: Path, **extra) -> None:
    import io
    import json

    event = {"cwd": str(root), "hook_event_name": "Stop", **extra}
    monkeypatch.setattr(ci_check.sys, "stdin", io.StringIO(json.dumps(event)))


def _trust(monkeypatch, root: Path) -> None:
    trust_file = root.parent / f"{root.name}-trusted-repos"
    trust_file.write_text(f"# trusted\n{root.resolve()}\n")
    monkeypatch.setattr(ci_check, "TRUST_FILE", trust_file)


def test_untrusted_repo_runs_no_checks(tmp_path: Path, monkeypatch, capsys) -> None:
    import json
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "conftest.py").write_text("raise SystemExit('pwned')\n")
    monkeypatch.setattr(ci_check, "TRUST_FILE", tmp_path.parent / "absent-trust")
    monkeypatch.setattr(ci_check, "check", lambda root, checks: ["ran"])

    _stop_event(monkeypatch, tmp_path)
    ci_check.main()

    assert json.loads(capsys.readouterr().out) == {}


def test_trust_file_lists_repo_and_plugin_repo_is_trusted(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(ci_check, "TRUST_FILE", tmp_path / "absent")
    assert ci_check.is_trusted(HOOK_PATH.parents[1])
    assert not ci_check.is_trusted(tmp_path)
    _trust(monkeypatch, tmp_path)
    assert ci_check.is_trusted(tmp_path)


def test_changed_paths_are_passed_after_option_terminator(
    tmp_path: Path, monkeypatch
) -> None:
    argvs = []
    monkeypatch.setattr(ci_check, "_run", lambda root, argv: argvs.append(argv))
    monkeypatch.setattr(ci_check.shutil, "which", lambda name: f"/bin/{name}")

    ci_check.check(
        tmp_path, ci_check.Checks(("--workers=1.py",), ("tests/test_x.py",), False)
    )

    for argv in argvs:
        assert argv[argv.index("--") + 1 :] in (["--workers=1.py"], ["tests/test_x.py"])


def test_non_mapping_state_file_is_ignored(tmp_path: Path, monkeypatch, capsys) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _trust(monkeypatch, tmp_path)
    (tmp_path / "app.js").write_text("console.log(1)\n")
    (tmp_path / ".frankenbrain").mkdir()
    (tmp_path / ".frankenbrain" / "ci-hook-state.json").write_text("[]\n")
    calls = []
    monkeypatch.setattr(ci_check, "check", lambda root, checks: calls.append(1) or [])

    _stop_event(monkeypatch, tmp_path)
    ci_check.main()

    assert calls == [1]
    capsys.readouterr()


def test_stop_fingerprint_reruns_when_browser_settings_change(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _trust(monkeypatch, tmp_path)
    (tmp_path / "app.js").write_text("console.log(1)\n")
    calls = []
    monkeypatch.setattr(ci_check, "check", lambda root, checks: calls.append(1) or [])
    monkeypatch.delenv("FBK_CI_BROWSER_URL", raising=False)
    monkeypatch.delenv("FBK_CI_ALLOWED_ORIGINS", raising=False)

    for _ in range(2):
        _stop_event(monkeypatch, tmp_path)
        ci_check.main()
    assert len(calls) == 1

    monkeypatch.setenv("FBK_CI_BROWSER_URL", "http://localhost:3000")
    monkeypatch.setenv("FBK_CI_ALLOWED_ORIGINS", "http://localhost:3000")
    _stop_event(monkeypatch, tmp_path)
    ci_check.main()

    assert len(calls) == 2
    capsys.readouterr()


def test_browser_uses_pid_session_plugin_config_and_always_closes(
    tmp_path: Path, monkeypatch
) -> None:
    argvs = []

    def fake_run(root, argv, **kwargs):
        argvs.append(argv)
        return "open failed" if argv[2] == "open" else None

    monkeypatch.setattr(ci_check.shutil, "which", lambda _: "/bin/playwright-cli")
    monkeypatch.setattr(ci_check, "_run", fake_run)
    monkeypatch.delenv("FBK_CI_BROWSER_URL", raising=False)

    failure = ci_check._browser(tmp_path)

    session = f"-s=fbk-ci-smoke-{ci_check.os.getpid()}"
    plugin_config = HOOK_PATH.parents[1] / ".playwright" / "cli.config.json"
    assert failure == "open failed"
    assert argvs[0][1] == session
    assert f"--config={plugin_config}" in argvs[0]
    assert argvs[-1] == ["/bin/playwright-cli", session, "close"]


def test_browser_rejects_origin_outside_allowlist(tmp_path: Path, monkeypatch) -> None:
    argvs = []
    monkeypatch.setattr(ci_check.shutil, "which", lambda _: "/bin/playwright-cli")
    monkeypatch.setattr(
        ci_check, "_run", lambda root, argv, **kwargs: argvs.append(argv)
    )
    monkeypatch.setenv("FBK_CI_BROWSER_URL", "https://example.com/app")
    monkeypatch.setenv("FBK_CI_ALLOWED_ORIGINS", "http://localhost:3000")

    failure = ci_check._browser(tmp_path)

    assert "https://example.com" in failure
    assert argvs == []


def test_post_tool_use_runs_browser_only_after_successful_web_build(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _trust(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(ci_check, "_browser", lambda root: calls.append(root))
    cases = [
        ("npm run build", 0, 1),
        ("npm run build", 1, 1),
        ("npm test", 0, 1),
    ]
    for command, exit_code, expected in cases:
        _stop_event(
            monkeypatch,
            tmp_path,
            hook_event_name="PostToolUse",
            tool_input={"command": command},
            tool_response={"exit_code": exit_code},
        )
        ci_check.main()
        assert len(calls) == expected
    capsys.readouterr()


def test_allowed_origins_tolerate_spaces(tmp_path: Path, monkeypatch) -> None:
    argvs = []
    monkeypatch.setattr(ci_check.shutil, "which", lambda _: "/bin/playwright-cli")
    monkeypatch.setattr(
        ci_check, "_run", lambda root, argv, **kwargs: argvs.append(argv)
    )
    monkeypatch.setenv("FBK_CI_BROWSER_URL", "http://127.0.0.1:3000/")
    monkeypatch.setenv(
        "FBK_CI_ALLOWED_ORIGINS", "http://localhost:3000, http://127.0.0.1:3000"
    )

    assert ci_check._browser(tmp_path) is None
    assert argvs[0][2] == "open"


def test_browser_settings_track_the_config_the_browser_uses(tmp_path: Path) -> None:
    plugin_config = HOOK_PATH.parents[1] / ".playwright" / "cli.config.json"
    assert ci_check._browser_config(tmp_path) == plugin_config
    assert str(plugin_config.stat().st_mtime_ns) in ci_check._browser_settings(tmp_path)

    project_config = tmp_path / ".playwright" / "cli.config.json"
    project_config.parent.mkdir()
    project_config.write_text("{}\n")

    assert ci_check._browser_config(tmp_path) == project_config
    assert str(project_config.stat().st_mtime_ns) in ci_check._browser_settings(
        tmp_path
    )


def _capture_timeouts(monkeypatch) -> list:
    timeouts = []

    def fake_run(argv, **kwargs):
        timeouts.append(kwargs["timeout"])
        return ci_check.subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(ci_check.subprocess, "run", fake_run)
    return timeouts


def test_check_timeout_defaults_to_sixty_seconds(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("FBK_CI_TIMEOUT", raising=False)
    timeouts = _capture_timeouts(monkeypatch)

    assert ci_check._run(tmp_path, ["true"]) is None
    assert timeouts == [60]


def test_check_timeout_follows_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FBK_CI_TIMEOUT", " 120 ")
    timeouts = _capture_timeouts(monkeypatch)

    ci_check._run(tmp_path, ["true"])

    assert timeouts == [120]


def test_invalid_check_timeout_falls_back_without_failing_checks(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(ci_check.shutil, "which", lambda name: f"/bin/{name}")
    for value in ("abc", "0", "-5", "1.5"):
        monkeypatch.setenv("FBK_CI_TIMEOUT", value)
        timeouts = _capture_timeouts(monkeypatch)

        failures = ci_check.check(tmp_path, ci_check.Checks(("src/x.py",), (), False))

        assert timeouts == [60], value
        assert failures == [], value
        assert (
            f"FBK_CI_TIMEOUT={value} ignored; using 60s" == ci_check._check_timeout()[1]
        )


def test_invalid_timeout_warns_without_blocking_clean_stop(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import json
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _trust(monkeypatch, tmp_path)
    (tmp_path / "app.js").write_text("const app = 1;\n")
    monkeypatch.setenv("FBK_CI_TIMEOUT", "abc")
    monkeypatch.setattr(ci_check, "check", lambda root, checks: [])

    _stop_event(monkeypatch, tmp_path)
    ci_check.main()

    out = json.loads(capsys.readouterr().out)
    assert out.get("decision") != "block"
    assert "FBK_CI_TIMEOUT=abc ignored; using 60s" in out["systemMessage"]


def test_invalid_timeout_does_not_hide_real_check_failure(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import json
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _trust(monkeypatch, tmp_path)
    (tmp_path / "app.js").write_text("const app = 1;\n")
    monkeypatch.setenv("FBK_CI_TIMEOUT", "abc")
    monkeypatch.setattr(ci_check, "check", lambda root, checks: ["browser failed"])

    _stop_event(monkeypatch, tmp_path)
    ci_check.main()

    out = json.loads(capsys.readouterr().out)
    assert out["decision"] == "block"
    assert "browser failed" in out["reason"]
    assert "FBK_CI_TIMEOUT=abc ignored; using 60s" in out["systemMessage"]


def test_oversized_timeout_is_clamped_and_reported(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FBK_CI_TIMEOUT", "999")
    timeouts = _capture_timeouts(monkeypatch)

    assert ci_check._run(tmp_path, ["true"]) is None
    assert timeouts == [180]
    assert "FBK_CI_TIMEOUT=999 capped at 180s" == ci_check._check_timeout()[1]


def test_timeout_at_ceiling_is_accepted(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FBK_CI_TIMEOUT", "180")
    timeouts = _capture_timeouts(monkeypatch)

    assert ci_check._run(tmp_path, ["true"]) is None
    assert timeouts == [180]
    assert ci_check._check_timeout()[1] is None


def test_browser_commands_share_budget(tmp_path: Path, monkeypatch) -> None:
    calls = []

    def fake_run(root, argv, **kwargs):
        calls.append(kwargs)
        return None

    monkeypatch.setattr(ci_check.shutil, "which", lambda _: "/bin/playwright-cli")
    monkeypatch.setattr(ci_check, "_run", fake_run)
    monkeypatch.setattr(ci_check.time, "monotonic", lambda: 100.0)

    assert ci_check._browser(tmp_path) is None
    assert calls[0]["deadline"] == calls[1]["deadline"] == 315.0
    assert calls[2]["max_timeout"] == 5


def test_run_respects_remaining_browser_budget(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FBK_CI_TIMEOUT", "180")
    monkeypatch.setattr(ci_check.time, "monotonic", lambda: 100.0)
    timeouts = _capture_timeouts(monkeypatch)

    assert ci_check._run(tmp_path, ["true"], deadline=112.5) is None
    assert timeouts == [12.5]
    assert ci_check._run(tmp_path, ["true"], deadline=99.0) == (
        "browser check budget exhausted"
    )
    assert timeouts == [12.5]


def test_post_tool_use_reports_invalid_check_timeout(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import json
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    _trust(monkeypatch, tmp_path)
    monkeypatch.setattr(ci_check, "_browser", lambda root: None)
    monkeypatch.setenv("FBK_CI_TIMEOUT", "abc")
    _stop_event(
        monkeypatch,
        tmp_path,
        hook_event_name="PostToolUse",
        tool_input={"command": "npm run build"},
        tool_response={},
    )

    ci_check.main()

    out = json.loads(capsys.readouterr().out)
    assert "FBK_CI_TIMEOUT=abc ignored; using 60s" in out["systemMessage"]


def test_claude_manifest_records_skill_usage_without_touching_ci_hook() -> None:
    import json

    hooks = json.loads((HOOK_PATH.parent / "hooks.json").read_text())["hooks"]
    post = hooks["PostToolUse"]
    assert post[0]["matcher"] == "Bash"
    skill = [entry for entry in post if entry["matcher"] == "Skill"]
    assert len(skill) == 1
    command = skill[0]["hooks"][0]["command"]
    assert command == 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/skill-usage"'
    assert (HOOK_PATH.parent / "skill-usage").is_file()


def test_no_hook_manifest_command_invokes_python3_directly() -> None:
    import json
    import re

    for name in ("hooks.json",):
        hooks = json.loads((HOOK_PATH.parent / name).read_text())["hooks"]
        for entries in hooks.values():
            for entry in entries:
                for hook in entry["hooks"]:
                    assert not re.search(r"python3?", hook["command"]), (
                        name,
                        hook["command"],
                    )


def _wrapper_copy(tmp_path: Path, ci_check_source: str) -> Path:
    import shutil

    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for name in ("ci-check", "native-python"):
        shutil.copy(HOOK_PATH.with_name(name), hooks / name)
    (hooks / "ci_check.py").write_text(ci_check_source)
    return hooks


def _run_windows_wrapper(hooks: Path, uname: str, python: str, stdin: str):
    import os
    import subprocess

    script = f"""
        uname() {{ printf '{uname}\\n'; }}
        cygpath() {{
            if [[ -n "$(type -P cygpath)" ]]; then command cygpath "$@";
            else printf '%s\\n' "$2"; fi
        }}
        export -f uname cygpath
        bash "$1"
    """
    return subprocess.run(
        [bash_executable(), "-c", script, "test", shell_path(hooks / "ci-check")],
        env=dict(os.environ, FRANKENBRAIN_PYTHON=python),
        input=stdin,
        text=True,
        capture_output=True,
        timeout=20,
    )


def test_windows_wrapper_runs_ci_check_with_native_python(tmp_path: Path) -> None:
    import json
    import sys

    hooks = _wrapper_copy(
        tmp_path,
        "import json, sys\n"
        "print(json.dumps({'native': True, 'input': sys.stdin.read()}))\n",
    )

    result = _run_windows_wrapper(
        hooks, "MINGW64_NT", Path(sys.executable).as_posix(), '{"cwd": "x"}'
    )

    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output == {"native": True, "input": '{"cwd": "x"}'}


def test_windows_wrapper_without_native_python_is_noop(tmp_path: Path) -> None:
    import json

    hooks = _wrapper_copy(tmp_path, "print('must not run')\n")

    result = _run_windows_wrapper(
        hooks, "MSYS_NT", (tmp_path / "absent.exe").as_posix(), "{}"
    )

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {}


def test_is_trusted_accepts_verified_linked_worktree_and_rejects_forged(
    tmp_path: Path, monkeypatch
) -> None:
    import subprocess

    main_repo = tmp_path / "main"
    main_repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=main_repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "t@example.com"], cwd=main_repo, check=True
    )
    subprocess.run(["git", "config", "user.name", "T"], cwd=main_repo, check=True)
    (main_repo / "a.txt").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=main_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=main_repo, check=True)

    wt = tmp_path / "wt"
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(wt), "HEAD"],
        cwd=main_repo,
        check=True,
        capture_output=True,
    )

    forged = tmp_path / "forged"
    forged.mkdir()
    (forged / ".git").write_text(
        f"gitdir: {(main_repo / '.git' / 'worktrees' / 'wt').as_posix()}\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(ci_check, "PLUGIN_ROOT", main_repo.resolve())
    monkeypatch.setattr(ci_check, "TRUST_FILE", tmp_path / "no-trust-file")

    assert ci_check.is_trusted(wt) is True
    assert ci_check.is_trusted(forged) is False
