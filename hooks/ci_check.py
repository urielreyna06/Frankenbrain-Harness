#!/usr/bin/env python3
"""Fast, change-scoped CI checks at the end of an FBK agent turn.

The hook never follows instructions from changed files. It uses Git filenames
only to select deterministic local checks. Successful fingerprints are cached
so an unchanged dirty worktree does not run the checks on every turn.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple


class Checks(NamedTuple):
    python_paths: tuple[str, ...]
    tests: tuple[str, ...]
    browser: bool


WEB_SUFFIXES = {".html", ".css", ".js", ".jsx", ".ts", ".tsx", ".vue", ".svelte"}
WEB_PARTS = {"frontend", "web", "pages", "routes", "app"}
WEB_ROUTE_MODULES = {"routes.py", "views.py", "urls.py"}
WEB_BUILD = re.compile(
    r"(?:^|[;&]\s*)(?:npm run|pnpm(?: run)?|yarn(?: run)?) build(?:\s|$)"
)
# The hook runs repo-controlled code (.venv tools, conftest.py, Playwright
# config), so it acts only in this plugin's own repo or in repos the operator
# listed, one absolute path per line, in a file outside any repo.
PLUGIN_ROOT = Path(__file__).resolve().parents[1]
TRUST_FILE = Path.home() / ".config" / "frankenbrain" / "ci-trusted-repos"


def _is_linked_worktree_of(candidate: Path, target: Path) -> bool:
    """True when *candidate* is a verified linked git worktree of *target*."""
    dot_git = candidate / ".git"
    if dot_git.is_symlink() or not dot_git.is_file():
        return False
    try:
        pointer = dot_git.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return False
    if not pointer.startswith("gitdir:"):
        return False
    try:
        admin = (candidate / pointer[len("gitdir:") :].strip()).resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if admin.parent.name != "worktrees":
        return False
    git_dir = admin.parent.parent
    if git_dir.name != ".git" or git_dir.parent.resolve() != target.resolve():
        return False
    try:
        back = (admin / "gitdir").read_text(encoding="utf-8").strip()
        return (admin / back).resolve(strict=True) == dot_git.resolve(strict=True)
    except (OSError, RuntimeError, UnicodeDecodeError):
        return False


def is_trusted(root: Path) -> bool:
    root = root.resolve()
    if root == PLUGIN_ROOT or _is_linked_worktree_of(root, PLUGIN_ROOT):
        return True
    try:
        lines = TRUST_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    trusted = {line.strip() for line in lines if line.strip()}
    return str(root) in trusted


def is_web_build(command: str) -> bool:
    return bool(WEB_BUILD.search(command))


def classify(root: Path, paths: tuple[str, ...]) -> Checks:
    python_paths = tuple(
        path for path in paths if path.endswith(".py") and (root / path).is_file()
    )
    tests = set(path for path in python_paths if path.startswith("tests/test_"))
    for path in python_paths:
        source = Path(path)
        if source.parts[0] == "src":
            candidate = f"tests/test_{source.stem}.py"
            if (root / candidate).is_file():
                tests.add(candidate)
    browser = any(
        Path(path).suffix in WEB_SUFFIXES
        or (
            path.endswith(".py")
            and (
                WEB_PARTS.intersection(Path(path).parts)
                or Path(path).name in WEB_ROUTE_MODULES
            )
        )
        for path in paths
    )
    return Checks(python_paths, tuple(sorted(tests)), browser)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "--no-optional-locks", *args],
        cwd=root,
        capture_output=True,
        check=False,
        timeout=15,
    )


def _changed_paths(root: Path) -> tuple[str, ...]:
    result = _git(root, "status", "--porcelain=v1", "--untracked-files=all", "-z")
    if result.returncode:
        return ()
    entries = result.stdout.decode("utf-8", "replace").split("\0")
    paths = []
    index = 0
    while index < len(entries) and entries[index]:
        entry = entries[index]
        paths.append(entry[3:])
        index += 2 if entry[:2].strip().startswith(("R", "C")) else 1
    return tuple(sorted(set(paths)))


SCOPE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}


def _scope_module():
    spec = importlib.util.spec_from_file_location(
        "fbk_ci_scope", PLUGIN_ROOT / "src" / "ci_scope.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _selfheal_line(
    state_dir: Path, session_id: str | None, log_text: str, fingerprint: str
) -> str:
    """Load the repo module by path, as with ci_scope; reporting is best effort."""
    try:
        spec = importlib.util.spec_from_file_location(
            "fbk_ci_selfheal_trigger", PLUGIN_ROOT / "src" / "ci_selfheal_trigger.py"
        )
        sys.path.insert(0, str(PLUGIN_ROOT))
        try:
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.path.pop(0)
        return module.trigger(state_dir, session_id, log_text, fingerprint)
    except Exception:
        return ""


def _scope_state_dir() -> Path:
    raw = os.environ.get("FBK_STATE_DIR")
    return Path(raw) if raw else Path.home() / ".local" / "state" / "frankenbrain"


def _scope_session(event: dict) -> str | None:
    session_id = event.get("session_id")
    return session_id if isinstance(session_id, str) and session_id else None


def _scope_track(event: dict, root: Path) -> None:
    """Register this session and record files it wrote. Never raises."""
    session_id = _scope_session(event)
    if session_id is None:
        return
    try:
        scope = _scope_module()
        state_dir = _scope_state_dir()
        if scope.read_session_start(state_dir, session_id) is None:
            scope.write_session_start(state_dir, session_id, time.time())
        tool_input = event.get("tool_input")
        if (
            event.get("hook_event_name") == "PostToolUse"
            and event.get("tool_name") in SCOPE_TOOLS
            and isinstance(tool_input, dict)
        ):
            raw = tool_input.get("file_path") or tool_input.get("notebook_path")
            if isinstance(raw, str) and raw:
                path = Path(raw)
                path = path if path.is_absolute() else root / path
                scope.record_touched(state_dir, session_id, path.resolve().as_posix())
    except Exception:
        return


def _scope_split(
    root: Path, paths: tuple[str, ...], event: dict
) -> tuple[tuple[str, ...], str]:
    """Return (own paths, note about foreign files). Fails closed: all own."""
    session_id = _scope_session(event)
    if session_id is None:
        return paths, ""
    try:
        scope = _scope_module()
        state_dir = _scope_state_dir()
        own, foreign = scope.split_scope(
            root,
            list(paths),
            scope.read_session_start(state_dir, session_id),
            touched=scope.touched_paths(state_dir, session_id),
        )
        return tuple(own), scope.format_foreign_note(foreign)
    except Exception:
        return paths, ""


def _fingerprint(root: Path, paths: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    for path in paths:
        digest.update(path.encode("utf-8", "replace"))
        try:
            stat = (root / path).stat()
            digest.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode())
        except OSError:
            digest.update(b"deleted")
    return digest.hexdigest()


DEFAULT_CHECK_TIMEOUT = 60
MAX_CHECK_TIMEOUT = 180
POST_TOOL_USE_BROWSER_BUDGET = 220
BROWSER_CLOSE_TIMEOUT = 5
# Pytest gets a longer floor: the mapped suites can take ~150-200 s. The
# smallest ci-check hook timeout in hooks/hooks.json is 240 s (PostToolUse,
# which only runs the browser path) and Stop allows 360 s, so 120 s keeps a
# >=15 s margin under both (240 - 15 = 225).
PYTEST_TIMEOUT_SECONDS = 120


class _TimeoutMessage(str):
    """A check failure caused by timeout, carrying the limit that expired."""

    def __new__(cls, text: str, timeout: float):
        obj = super().__new__(cls, text)
        obj.timeout = timeout
        return obj


class CheckResult(list):
    """Failures (blocking) plus warnings (non-blocking, e.g. pytest timeout)."""

    def __init__(self, failures=(), warnings=()):
        super().__init__(failures)
        self.warnings = tuple(warnings)


def _check_timeout() -> tuple[int, str | None]:
    """Seconds each check command may run, from FBK_CI_TIMEOUT (spec 001)."""
    raw = os.environ.get("FBK_CI_TIMEOUT")
    if raw is None:
        return DEFAULT_CHECK_TIMEOUT, None
    try:
        seconds = int(raw.strip())
    except ValueError:
        seconds = 0
    if seconds > MAX_CHECK_TIMEOUT:
        return MAX_CHECK_TIMEOUT, f"FBK_CI_TIMEOUT={raw} capped at {MAX_CHECK_TIMEOUT}s"
    if seconds > 0:
        return seconds, None
    notice = f"FBK_CI_TIMEOUT={raw} ignored; using {DEFAULT_CHECK_TIMEOUT}s"
    return DEFAULT_CHECK_TIMEOUT, notice


def _run(
    root: Path,
    argv: list[str],
    *,
    deadline: float | None = None,
    max_timeout: int | None = None,
) -> str | None:
    timeout = _check_timeout()[0]
    if max_timeout is not None:
        timeout = min(timeout, max_timeout)
    if Path(argv[0]).stem == "pytest":
        timeout = max(timeout, PYTEST_TIMEOUT_SECONDS)
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "browser check budget exhausted"
        timeout = min(timeout, remaining)
    try:
        result = subprocess.run(
            argv,
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        return _TimeoutMessage(f"{' '.join(argv)}: {error}", timeout)
    except OSError as error:
        return f"{' '.join(argv)}: {error}"
    if result.returncode:
        tail = (result.stdout + result.stderr)[-1500:]
        return f"{' '.join(argv)} failed ({result.returncode}): {tail}"
    return None


def _browser_config(root: Path) -> Path:
    project_config = root / ".playwright" / "cli.config.json"
    if project_config.is_file():
        return project_config
    return PLUGIN_ROOT / ".playwright" / "cli.config.json"


def _browser_settings(root: Path) -> tuple[str, str, str]:
    config = _browser_config(root)
    return (
        os.environ.get("FBK_CI_BROWSER_URL", "about:blank"),
        os.environ.get("FBK_CI_ALLOWED_ORIGINS", ""),
        str(config.stat().st_mtime_ns) if config.is_file() else "",
    )


def _browser(root: Path) -> str | None:
    playwright = shutil.which("playwright-cli")
    if not playwright:
        return "playwright-cli is unavailable for browser checks"
    session = f"fbk-ci-smoke-{os.getpid()}"
    url = os.environ.get("FBK_CI_BROWSER_URL", "about:blank")
    if url != "about:blank":
        from urllib.parse import urlparse

        origin = urlparse(url).scheme + "://" + urlparse(url).netloc
        allowed = {
            entry.strip()
            for entry in os.environ.get("FBK_CI_ALLOWED_ORIGINS", "").split(",")
        }
        if origin not in allowed:
            return f"browser URL origin {origin} is not in FBK_CI_ALLOWED_ORIGINS"
    try:
        deadline = time.monotonic() + (
            POST_TOOL_USE_BROWSER_BUDGET - BROWSER_CLOSE_TIMEOUT
        )
        config = _browser_config(root)
        open_command = [playwright, f"-s={session}", "open", url]
        if config.is_file():
            open_command.append(f"--config={config}")
        failure = _run(root, open_command, deadline=deadline)
        if failure:
            return failure
        evidence = root / ".frankenbrain" / "ci-evidence"
        evidence.mkdir(parents=True, exist_ok=True)
        return _run(
            root,
            [
                playwright,
                f"-s={session}",
                "screenshot",
                f"--filename={evidence / 'browser.png'}",
            ],
            deadline=deadline,
        )
    finally:
        _run(
            root,
            [playwright, f"-s={session}", "close"],
            max_timeout=BROWSER_CLOSE_TIMEOUT,
        )


def _tool(root: Path, name: str) -> str | None:
    """Repo .venv first (POSIX only: on Windows it is a Linux venv), then beside
    sys.executable (Windows venv), then PATH."""
    repo_tool = root / ".venv" / "bin" / name
    if os.name != "nt" and repo_tool.is_file():
        return str(repo_tool)
    for candidate in (name, f"{name}.exe"):
        beside = Path(sys.executable).parent / candidate
        if beside.is_file():
            return str(beside)
    return shutil.which(name)


def check(root: Path, checks: Checks) -> list[str]:
    failures = []
    warnings: list[str] = []
    if checks.python_paths:
        black_command = _tool(root, "black")
        failure = (
            _run(root, [black_command, "--check", "--", *checks.python_paths])
            if black_command
            else "Black unavailable; Python changes were not linted"
        )
        if failure:
            failures.append(failure)
    if checks.tests:
        pytest_command = _tool(root, "pytest")
        failure = (
            _run(root, [pytest_command, "-q", "--", *checks.tests])
            if pytest_command
            else "pytest unavailable; changed Python tests were not run"
        )
        if failure:
            if isinstance(failure, _TimeoutMessage):
                warnings.append(
                    f"pytest excedio {failure.timeout:g} s; resultado no "
                    "verificado: corre la suite fuera del hook"
                )
            else:
                failures.append(failure)
    if checks.browser:
        failure = _browser(root)
        if failure:
            failures.append(failure)
    return CheckResult(failures, warnings)


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except (ValueError, OSError):
        print("{}")
        return
    if not isinstance(event, dict):
        print("{}")
        return
    if event.get("stop_hook_active"):
        print("{}")
        return
    raw_cwd = event.get("cwd")
    cwd = Path(raw_cwd if isinstance(raw_cwd, str) and raw_cwd else os.getcwd())
    cwd = cwd.resolve()
    result = _git(cwd, "rev-parse", "--show-toplevel")
    if result.returncode:
        print("{}")
        return
    root = Path(result.stdout.decode().strip())
    if not is_trusted(root):
        print("{}")
        return
    _scope_track(event, root)
    if event.get("hook_event_name") == "PostToolUse":
        tool_input = event.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        response = event.get("tool_response")
        exit_code = response.get("exit_code") if isinstance(response, dict) else None
        if not isinstance(command, str) or not is_web_build(command) or exit_code:
            print("{}")
            return
        messages = [m for m in (_check_timeout()[1], _browser(root)) if m]
        print(json.dumps({"systemMessage": "\n".join(messages)}) if messages else "{}")
        return
    paths, foreign_note = _scope_split(root, _changed_paths(root), event)
    checks = classify(root, paths)
    if not (checks.python_paths or checks.browser):
        print(json.dumps({"systemMessage": foreign_note}) if foreign_note else "{}")
        return
    notice = "\n".join(m for m in (_check_timeout()[1], foreign_note) if m) or None
    state = root / ".frankenbrain" / "ci-hook-state.json"
    relevant_paths = tuple(
        path
        for path in paths
        if path.endswith(".py") or Path(path).suffix in WEB_SUFFIXES
    )
    fingerprint = _fingerprint(root, relevant_paths)
    fingerprint = hashlib.sha256(
        (fingerprint + repr(_browser_settings(root))).encode("utf-8")
    ).hexdigest()
    try:
        previous = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    if isinstance(previous, dict) and previous.get("fingerprint") == fingerprint:
        print(json.dumps({"systemMessage": notice}) if notice else "{}")
        return
    failures = check(root, checks)
    if failures:
        reason = (
            "FBK CI found failures. Delegate diagnosis to the ci agent: "
            + "\n".join(failures)
        )
        issue_line = _selfheal_line(
            _scope_state_dir(),
            _scope_session(event),
            "\n".join(failures),
            fingerprint,
        )
        if issue_line:
            reason += "\n" + issue_line
        output = {"decision": "block", "reason": reason}
        if notice:
            output["systemMessage"] = notice
        print(json.dumps(output))
        return
    state.parent.mkdir(parents=True, exist_ok=True)
    warnings = getattr(failures, "warnings", ())
    if not warnings:
        state.write_text(
            json.dumps({"fingerprint": fingerprint}) + "\n", encoding="utf-8"
        )
    notice = "\n".join(m for m in (notice, *warnings) if m) or None
    print(json.dumps({"systemMessage": notice}) if notice else "{}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"systemMessage": f"FBK CI hook could not run: {error}"}))
