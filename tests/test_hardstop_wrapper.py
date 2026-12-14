"""The hooks/hardstop launcher must reach the live core from any project."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.hook_shell_support import bash_executable, shell_path

ROOT = Path(__file__).resolve().parents[1]
RECURSIVE_REMOVE = json.dumps(
    {
        "session_id": "s",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "rm -rf build"},
    }
)


def _run(cwd: Path, core: Path, mode: str = "attended") -> subprocess.CompletedProcess:
    env = dict(
        os.environ,
        FRANKENBRAIN_CORE=core.as_posix(),
        FRANKENBRAIN_PYTHON=Path(sys.executable).as_posix(),
        FBK_LANE_MODE=mode,
    )
    env.pop("PYTHONSAFEPATH", None)
    return subprocess.run(
        [bash_executable(), shell_path(ROOT / "hooks/hardstop"), "claude"],
        input=RECURSIVE_REMOVE,
        text=True,
        capture_output=True,
        cwd=cwd,
        env=env,
    )


def test_project_src_package_does_not_shadow_the_core(tmp_path):
    """A project with its own src/ package (any Python repo, an older FBK
    worktree) must not hide src.hardstop from the core."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/__init__.py").write_text("")
    result = _run(tmp_path, ROOT)
    assert result.returncode == 0, result.stderr
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "ask"


@pytest.mark.parametrize("mode,action", [("attended", "ask"), ("unattended", "deny")])
def test_core_failure_fails_closed(tmp_path, mode, action):
    """If the core cannot run, the hook must still decide; a non-zero exit
    is non-blocking in Claude Code and would let the tool through."""
    broken = tmp_path / "core"
    broken.mkdir()
    result = _run(tmp_path, broken, mode)
    assert result.returncode == 0
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == action
    assert "core" in decision["permissionDecisionReason"].lower()


@pytest.mark.parametrize(
    "hook,module,args",
    [
        ("hardstop", "hardstop", ["claude"]),
        ("session-start", "session_bootstrap", []),
        ("workload-route", "workload_hook", []),
    ],
)
def test_windows_hooks_prefer_native_python_and_convert_paths(
    tmp_path, hook, module, args
):
    """Exercise the Windows shell branch with a real Python module, no WSL."""
    import sys

    core = tmp_path / "live core"
    (core / "src").mkdir(parents=True)
    (core / "src/__init__.py").write_text("")
    (core / f"src/{module}.py").write_text(
        "import json, os, sys\n"
        "print(json.dumps({'module': __name__, 'args': sys.argv[1:], 'path': os.environ['PYTHONPATH'], 'input': sys.stdin.read()}))\n"
    )
    conversions = tmp_path / "conversions"
    env = dict(
        os.environ,
        FRANKENBRAIN_CORE=core.as_posix(),
        FRANKENBRAIN_PYTHON=Path(sys.executable).as_posix(),
        XDG_CONFIG_HOME=(tmp_path / "config").as_posix(),
        CONVERSIONS=conversions.as_posix(),
    )
    script = """
        uname() { printf 'MINGW64_NT\n'; }
        cygpath() {
            printf '%s\n' "$1" >> "$CONVERSIONS"
            if [[ -n "$(type -P cygpath)" ]]; then
                command cygpath "$@"
            else
                printf '%s\n' "$2"
            fi
        }
        wsl.exe() { printf 'WSL must not run\n' >&2; return 99; }
        export -f uname cygpath wsl.exe
        source "$1" "${@:2}"
    """
    result = subprocess.run(
        [
            bash_executable(),
            "-c",
            script,
            "test",
            shell_path(ROOT / "hooks" / hook),
            *args,
        ],
        env=env,
        cwd=tmp_path,
        input=RECURSIVE_REMOVE,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output["module"] == f"__main__"
    assert Path(output["path"]) == core
    assert output["input"] == RECURSIVE_REMOVE
    assert "-w" in conversions.read_text().splitlines()
    if hook == "session-start":
        assert "--launcher" in output["args"]
        assert "fbk.ps1" in " ".join(output["args"])


@pytest.mark.parametrize(
    "harness,mode,action",
    [
        ("claude", "attended", "ask"),
        ("claude", "unattended", "deny"),
        ("codex", "attended", "deny"),
    ],
)
def test_windows_missing_both_engines_fails_closed(tmp_path, harness, mode, action):
    env = dict(
        os.environ,
        FRANKENBRAIN_CORE=tmp_path.as_posix(),
        FRANKENBRAIN_WSL_CORE="",
        FRANKENBRAIN_PYTHON=(tmp_path / "absent.exe").as_posix(),
        XDG_CONFIG_HOME=(tmp_path / "config").as_posix(),
        FBK_LANE_MODE=mode,
    )
    script = """
        uname() { printf 'MSYS_NT\n'; }
        cygpath() {
            if [[ -n "$(type -P cygpath)" ]]; then command cygpath "$@";
            else printf '%s\n' "$2"; fi
        }
        command() {
            if [[ "$1" == -v && "${2:-}" == wsl.exe ]]; then return 1; fi
            builtin command "$@"
        }
        export -f uname cygpath command
        source "$1" "$2"
    """
    result = subprocess.run(
        [
            bash_executable(),
            "-c",
            script,
            "test",
            shell_path(ROOT / "hooks/hardstop"),
            harness,
        ],
        env=env,
        input=RECURSIVE_REMOVE,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)
    decision = payload["hookSpecificOutput"] if harness == "claude" else payload
    assert decision["permissionDecision"] == action


@pytest.mark.parametrize("hook", ["hardstop", "session-start", "workload-route"])
def test_windows_hooks_keep_wsl_as_fallback_only_without_native_python(tmp_path, hook):
    env = dict(
        os.environ,
        FRANKENBRAIN_CORE=tmp_path.as_posix(),
        FRANKENBRAIN_WSL_CORE="/mnt/a/live core",
        FRANKENBRAIN_PYTHON=(tmp_path / "absent.exe").as_posix(),
        XDG_CONFIG_HOME=(tmp_path / "config").as_posix(),
    )
    script = """
        uname() { printf 'CYGWIN_NT\n'; }
        cygpath() {
            if [[ -n "$(type -P cygpath)" ]]; then command cygpath "$@";
            else printf '%s\n' "$2"; fi
        }
        wsl.exe() { cat >/dev/null; printf '{"engine":"wsl"}\n'; }
        env() {
            if [[ " $* " == *" wsl.exe "* ]]; then
                cat >/dev/null
                printf '{"engine":"wsl"}\n'
            else
                command env "$@"
            fi
        }
        export -f uname cygpath wsl.exe env
        source "$1" claude
    """
    result = subprocess.run(
        [bash_executable(), "-c", script, "test", shell_path(ROOT / "hooks" / hook)],
        env=env,
        input=RECURSIVE_REMOVE,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"engine": "wsl"}


def test_windows_default_interpreter_is_the_core_venv(tmp_path):
    python_exe = tmp_path / ".venv/Scripts/python.exe"
    python_exe.parent.mkdir(parents=True)
    python_exe.write_text("placeholder, never executed")
    python_exe.chmod(0o700)
    env = {
        key: value for key, value in os.environ.items() if key != "FRANKENBRAIN_PYTHON"
    }
    result = subprocess.run(
        [
            bash_executable(),
            "-c",
            """
        cygpath() {
            if [[ -n "$(type -P cygpath)" ]]; then command cygpath "$@";
            else printf '%s\n' "$2"; fi
        }
        source "$1"
        prepare_native_python "$2" || exit 1
        printf '%s\n' "$NATIVE_PYTHON"
    """,
            "test",
            shell_path(ROOT / "hooks/native-python"),
            tmp_path.as_posix(),
        ],
        env=env,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    native = result.stdout.strip()
    if sys.platform == "win32":
        # Git Bash mounts %TEMP% as /tmp, so the same file can print as
        # /tmp/... or /c/.../Temp/...; compare the resolved Windows paths.
        mixed = subprocess.run(
            [bash_executable(), "-c", 'cygpath -m "$1"', "test", native],
            text=True,
            capture_output=True,
            timeout=20,
        )
        assert mixed.returncode == 0, mixed.stderr
        assert Path(mixed.stdout.strip()).resolve() == python_exe.resolve()
    else:
        assert native == shell_path(python_exe)


def test_windows_broken_native_module_fails_closed_without_switching_to_wsl(tmp_path):
    import sys

    (tmp_path / "src").mkdir()
    (tmp_path / "src/__init__.py").write_text("")
    (tmp_path / "src/hardstop.py").write_text("raise SystemExit(17)\n")
    env = dict(
        os.environ,
        FRANKENBRAIN_CORE=tmp_path.as_posix(),
        FRANKENBRAIN_PYTHON=Path(sys.executable).as_posix(),
    )
    result = subprocess.run(
        [
            bash_executable(),
            "-c",
            """
        uname() { printf 'MINGW64_NT\n'; }
        cygpath() {
            if [[ -n "$(type -P cygpath)" ]]; then command cygpath "$@";
            else printf '%s\n' "$2"; fi
        }
        wsl.exe() { printf '{"unexpected":"WSL"}\n'; }
        export -f uname cygpath wsl.exe
        source "$1" claude
    """,
            "test",
            shell_path(ROOT / "hooks/hardstop"),
        ],
        env=env,
        input=RECURSIVE_REMOVE,
        text=True,
        capture_output=True,
        timeout=20,
    )
    assert result.returncode == 0
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert output["permissionDecision"] == "ask"
    assert "exit 17" in output["permissionDecisionReason"]
