"""Dispatch Codex hooks without resolving Windows' WSL bash launcher."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def find_git_bash(*, windows: bool | None = None, candidates=()) -> str | None:
    """Return Git Bash, never the System32 WSL launcher."""
    is_windows = os.name == "nt" if windows is None else windows
    if not is_windows:
        return shutil.which("bash")
    env = os.environ
    defaults = (
        Path(env.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe",
        Path(env.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
        / "Git/bin/bash.exe",
        Path(env.get("LOCALAPPDATA", "")) / "Programs/Git/bin/bash.exe",
    )
    for path in (*candidates, *defaults, shutil.which("bash")):
        if (
            path
            and Path(path).is_file()
            and not (
                {"system32", "sysnative"} & {part.lower() for part in Path(path).parts}
            )
        ):
            return str(path)
    return None


def core_path() -> Path:
    configured = os.environ.get("FRANKENBRAIN_CORE")
    pointer = (
        Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
        / "frankenbrain/core"
    )
    if not configured and pointer.is_file():
        configured = pointer.read_text(encoding="utf-8").splitlines()[0].strip()
    if not configured and "plugins/cache" in ROOT.as_posix().lower():
        raise RuntimeError("Live Frankenbrain core is not configured")
    core = Path(configured) if configured else ROOT
    if not (core / "src/hardstop.py").is_file():
        raise RuntimeError(f"Live Frankenbrain core is unavailable: {core}")
    return core


def resolve_python(core: Path, *, windows: bool | None = None) -> str:
    """Prefer explicit FRANKENBRAIN_PYTHON, then core's OS venv, else sys.executable."""
    configured = os.environ.get("FRANKENBRAIN_PYTHON")
    if configured and Path(configured).is_file():
        return configured
    is_windows = os.name == "nt" if windows is None else windows
    candidates: list[Path] = []
    if is_windows:
        candidates.append(core / ".venv/Scripts/python.exe")
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            candidates.append(
                Path(local_app_data) / "frankenbrain/venv/Scripts/python.exe"
            )
    else:
        candidates.append(core / ".venv/bin/python")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def python_env(core: Path) -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONPATH": str(core),
        "PYTHONSAFEPATH": "1",
        "PYTHONUTF8": "1",
        "FRANKENBRAIN_CORE": str(core),
    }


def run_hardstop(core: Path, args: list[str]) -> None:
    python = resolve_python(core)
    result = subprocess.run(
        [python, "-P", "-m", "src.hardstop", "--harness", "codex", *args],
        input=sys.stdin.read(),
        text=True,
        capture_output=True,
        cwd=core,
        env=python_env(core),
        timeout=8,
        check=True,
    )
    if not result.stdout.strip():
        return
    decision = json.loads(result.stdout)
    if decision.get("permissionDecision") not in ("allow", "ask", "deny"):
        raise ValueError("hardstop returned no permission decision")
    print(result.stdout, end="")


def run_session_start(core: Path, args: list[str]) -> None:
    bash = find_git_bash()
    if bash is None:
        raise RuntimeError("Git Bash is unavailable")
    env = {
        **python_env(core),
        "FRANKENBRAIN_HARNESS": "codex",
        "FRANKENBRAIN_PYTHON": resolve_python(core),
    }
    result = subprocess.run(
        [bash, str(ROOT / "hooks/session-start"), *args],
        input=sys.stdin.read(),
        text=True,
        capture_output=True,
        env=env,
        timeout=30,
        check=True,
    )
    print(result.stdout, end="")


def run_ci_check(core: Path, args: list[str]) -> None:
    python = resolve_python(core)
    result = subprocess.run(
        [python, "-P", str(ROOT / "hooks/ci_check.py"), *args],
        input=sys.stdin.read(),
        text=True,
        capture_output=True,
        cwd=core,
        env=python_env(core),
        timeout=350,
        check=True,
    )
    print(result.stdout, end="")


def run_learning_capture(core: Path, args: list[str]) -> None:
    payload = sys.stdin.read()
    if not payload:
        return
    state = Path(
        os.environ.get("FBK_STATE_DIR", Path.home() / ".local/state/frankenbrain")
    )
    state.mkdir(parents=True, exist_ok=True)
    python = resolve_python(core)
    with (state / "learning-capture.log").open("a", encoding="utf-8") as log:
        process = subprocess.Popen(
            [python, "-P", "-m", "src.learning_capture", *args],
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=subprocess.STDOUT,
            cwd=core,
            env=python_env(core),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            process.stdin.write(payload.encode("utf-8"))
        finally:
            process.stdin.close()


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in (
        "hardstop",
        "session-start",
        "ci-check",
        "learning-capture",
    ):
        print("Unknown Codex hook", file=sys.stderr)
        return 2
    hook, *rest = args
    try:
        core = core_path()
        if hook == "hardstop":
            run_hardstop(core, rest[1:] if rest and rest[0] == "codex" else rest)
        elif hook == "session-start":
            run_session_start(core, rest)
        elif hook == "ci-check":
            run_ci_check(core, rest)
        else:
            run_learning_capture(core, rest)
    except Exception as error:  # hook boundary must return a valid decision
        if hook == "hardstop":
            print(
                json.dumps(
                    {
                        "permissionDecision": "deny",
                        "permissionDecisionReason": f"Frankenbrain hardstop failed: {error}",
                    }
                )
            )
        elif hook == "session-start":
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "SessionStart",
                            "additionalContext": f"Frankenbrain bootstrap unavailable: {error}",
                        }
                    }
                )
            )
        else:
            print(f"Frankenbrain {hook} failed: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
