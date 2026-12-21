"""B21 delegation preference gate: delegate by default, never silently go direct.

Direct work is only possible with an explicit, recorded authorization.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import tomllib
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from src.delegate_budget import Budget, estimate_tokens
from src.delegate_fallback import (
    FallbackPolicy,
    classify_failure,
    classify_plain_output,
    next_action,
)
from src.delegate_record import DispatchRecord
from src.delegate_scope import ScopeError, check_scope, guarded_run
from src.delegate_validate import persist_if_valid, validate_output
from src.file_lock import lock_exclusive, unlock


@dataclass(frozen=True)
class DelegationTask:
    task_id: str
    prompt: str
    repo: str
    cwd: str
    agent: str
    route: str
    prefer_delegate: bool = True
    allow_direct: bool = False
    allow_direct_reason: str | None = None
    sandbox: Literal["read-only", "workspace-write"] = "workspace-write"
    opencode_agent: str | None = None
    attach: tuple[str, ...] = ()


@dataclass(frozen=True)
class GateDecision:
    status: Literal["dispatch", "blocked", "direct"]
    reason: str
    record: DispatchRecord


@dataclass(frozen=True)
class TierDecision:
    tier: Literal["light", "medium", "heavy"]
    confidence: float
    escalated: bool
    reason: str


def select_model_tier(
    task_text: str,
    *,
    file_count: int = 1,
    is_security_sensitive: bool = False,
    confidence_threshold: float = 0.70,
) -> TierDecision:
    """Suggest a model tier from explicit task cues without changing dispatch."""
    if not 0 < confidence_threshold <= 1.0:
        raise ValueError("confidence_threshold must be in (0, 1]")
    if file_count < 1:
        raise ValueError("file_count must be positive")

    prompt = " ".join(task_text.lower().split())
    if is_security_sensitive or re.search(
        r"\b(security|secure|auth|authentication|authorization|credential|secret|"
        r"seguridad|autenticaci[oó]n|autorizaci[oó]n)\b",
        prompt,
    ):
        decision = TierDecision("heavy", 0.95, True, "security-sensitive task")
    elif re.search(r"\b(migrat\w*|migraci[oó]n\w*)\b", prompt):
        decision = TierDecision("heavy", 0.90, True, "migration task")
    elif file_count >= 3 and re.search(
        r"\b(architecture|architectural|arquitectura)\b", prompt
    ):
        decision = TierDecision("heavy", 0.90, True, "multi-file architecture task")
    elif file_count <= 2 and re.search(
        r"\b(typo|format|formatting|read.only|inspect|review|document|docs|"
        r"errata|formato|lectura|revisar|documentaci[oó]n)\b",
        prompt,
    ):
        decision = TierDecision(
            "light", 0.90, False, "clear small read-only or edit task"
        )
    elif (
        re.search(
            r"\b(feature|refactor|test|implement|add|update|fix|"
            r"funcionalidad|prueba|implementar|agregar|actualizar)\b",
            prompt,
        )
        and len(prompt.split()) >= 4
    ):
        decision = TierDecision("medium", 0.80, False, "scoped implementation task")
    else:
        decision = TierDecision("medium", 0.55, False, "task scope is unclear")

    if decision.confidence < confidence_threshold:
        return TierDecision(
            "heavy", decision.confidence, True, "low confidence: " + decision.reason
        )
    return decision


def preference_gate(
    task: DelegationTask, *, allowlist: Iterable[str], executor_available: bool
) -> GateDecision:
    """Decide dispatch/blocked/direct for ``task``; always returns a record."""
    paths = [str(a) for a in allowlist]

    def decide(status: str, reason: str) -> GateDecision:
        record = DispatchRecord(
            agent=task.agent,
            route=task.route,
            repo=task.repo,
            cwd=task.cwd,
            allowlist=paths,
            reason=reason,
            task_id=task.task_id,
            attempt=0,
        )
        return GateDecision(status, reason, record)  # type: ignore[arg-type]

    try:
        check_scope(task.cwd, task.repo, paths)
    except ScopeError as error:
        return decide("blocked", error.reason)

    authorized = bool(task.allow_direct_reason and task.allow_direct_reason.strip())
    if task.allow_direct and not authorized:
        return decide("blocked", "direct_without_recorded_authorization")
    if task.prefer_delegate and not executor_available:
        if task.allow_direct:
            return decide("direct", f"direct_authorized: {task.allow_direct_reason}")
        return decide("blocked", "no_executor_available")
    return decide("dispatch", "dispatch")


# --- bounded dispatcher -----------------------------------------------------


CLAUDE_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
CODEX_EFFORTS = frozenset({"minimal", "low", "medium", "high", "xhigh"})
AGY_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
MUSE_EFFORTS = frozenset(
    {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
)
DEFAULT_TIMEOUT_S = 600
STDIN_ROUTES = ("claude:", "codex:")
JSON_OUTPUT_ROUTES = ("claude:", "opencode:", "agy:")


SANDBOX_MODES = frozenset({"read-only", "workspace-write"})
READ_ONLY_SANDBOX_PROVIDERS = frozenset({"codex"})
_OPENCODE_AGENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _validate_attach_path(raw_file: str, repo: Path) -> str:
    """Resolve and confine an OpenCode ``-f`` attachment strictly inside ``repo``,
    excluding ``vault/``, symlinks, traversal, ADS, and non-files."""
    file_str = str(raw_file)
    if not file_str or file_str.startswith("-"):
        raise ValueError(f"invalid attach path: {file_str}")
    repo_root = repo.resolve(strict=True)
    raw_path = Path(file_str)
    candidate = raw_path if raw_path.is_absolute() else repo_root / raw_path
    if ".." in candidate.parts or not candidate.is_relative_to(repo_root):
        raise ValueError(f"attach_outside_repo: {file_str}")
    rel = candidate.relative_to(repo_root)
    if any(":" in part for part in rel.parts):
        raise ValueError(f"invalid attach path: {file_str}")
    if rel.parts and rel.parts[0].lower() == "vault":
        raise ValueError(f"attach_in_vault_forbidden: {file_str}")
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"attach_not_file: {file_str}") from exc
    if resolved != candidate or not resolved.is_relative_to(repo_root):
        raise ValueError(f"attach_redirected: {file_str}")
    if not resolved.is_file():
        raise ValueError(f"attach_not_file: {file_str}")
    return str(resolved)


def build_command(task: DelegationTask, cwd: str | os.PathLike[str]) -> list[str]:
    """Build the CLI argv for ``task.route``; ``cwd`` is the *resolved* cwd.

    Claude and codex receive the prompt on stdin (see ``dispatch``), never in
    argv. opencode takes it as a positional message after ``--`` so it cannot
    parse as a flag. agy requires a single attached ``--print=<prompt>``
    argument. muse takes a positional prompt after its options. No route ever
    adds a bypass/dangerous flag.
    """
    if task.sandbox not in SANDBOX_MODES:
        raise ValueError(f"invalid sandbox: {task.sandbox}")
    kind, _, spec = task.route.partition(":")
    if task.sandbox == "read-only" and kind not in READ_ONLY_SANDBOX_PROVIDERS:
        raise ValueError(f"read-only sandbox not supported for provider: {kind}")
    if task.attach and kind != "opencode":
        raise ValueError("attach only supported for opencode routes")
    if task.opencode_agent is not None and kind != "opencode":
        raise ValueError("opencode_agent only supported for opencode routes")
    if spec.startswith("-"):  # a model must never parse as a CLI flag
        raise ValueError(f"unknown route: {task.route}")
    if kind == "claude" and spec:
        model, _, effort = spec.partition(":")
        if not model or (effort and effort not in CLAUDE_EFFORTS):
            raise ValueError(f"unknown route: {task.route}")
        flags = ["--effort", effort] if effort else []
        return [
            "claude", "--model", model, "--print", "--output-format", "json", *flags
        ]  # fmt: skip
    if kind == "codex" and spec:
        model, _, effort = spec.partition(":")
        if not model or (effort and effort not in CODEX_EFFORTS):
            raise ValueError(f"unknown route: {task.route}")
        config = ["-c", f"model_reasoning_effort={effort}"] if effort else []
        return [
            "codex", "exec", "--sandbox", task.sandbox, "-C", str(cwd),
            "-m", model, *config, "-",
        ]  # fmt: skip
    if kind == "agy" and spec:
        model, _, effort = spec.partition(":")
        if not model or (effort and effort not in AGY_EFFORTS):
            raise ValueError(f"unknown route: {task.route}")
        flags = ["--effort", effort] if effort else []
        return [
            "agy", "--model", model, "--output-format", "json", *flags,
            f"--print={task.prompt}",
        ]  # fmt: skip
    if kind == "muse" and spec:
        model, separator, effort = spec.partition(":")
        if (
            not _ROUTE_RE.fullmatch(task.route)
            or not model
            or (separator and effort not in MUSE_EFFORTS)
        ):
            raise ValueError(f"unknown route: {task.route}")
        flags = ["--reasoning-effort", effort] if effort else []
        return [
            "muse", "exec", "--json", "--model", model, *flags,
            "--workspace", str(cwd), "--", task.prompt,
        ]  # fmt: skip
    if kind == "opencode" and spec:
        model, _, effort = spec.partition(":")
        variant = ["--variant", effort] if effort else []
        agent_flags: list[str] = []
        if task.opencode_agent is not None:
            if not _OPENCODE_AGENT_RE.fullmatch(task.opencode_agent):
                raise ValueError(f"invalid opencode_agent: {task.opencode_agent}")
            agent_flags = ["--agent", task.opencode_agent]
        attach_flags: list[str] = []
        if task.attach:
            repo_path = Path(task.repo)
            for raw_file in task.attach:
                safe_file = _validate_attach_path(raw_file, repo_path)
                attach_flags.extend(["-f", safe_file])
        return [
            "opencode",
            "run",
            "-m",
            model,
            *variant,
            *agent_flags,
            "--dir",
            str(cwd),
            "--format",
            "json",
            *attach_flags,
            "--",
            task.prompt,
        ]
    raise ValueError(f"unknown route: {task.route}")


# cmd.exe re-parses the arguments of .cmd/.bat files (BatBadBut), so a shim
# such as npm's codex.cmd only gets arguments free of these characters.
_CMD_SHIM_UNSAFE = frozenset('&|<>^%!"\r\n')


def resolve_launcher(
    argv: list[str],
    *,
    windows: bool = os.name == "nt",
    which: Callable[[str], str | None] | None = None,
) -> list[str]:
    """Resolve ``argv[0]`` on Windows, where CreateProcess ignores PATHEXT.

    POSIX argv is returned unchanged. An unresolvable CLI raises
    FileNotFoundError and an unsafe argument to a .cmd/.bat shim raises
    OSError; ``dispatch`` reports both as ``spawn_error``.
    """
    if not windows:
        return argv
    path = (which or shutil.which)(argv[0])
    if path is None:
        raise FileNotFoundError(argv[0])
    if path.lower().endswith((".cmd", ".bat")) and any(
        set(arg) & _CMD_SHIM_UNSAFE for arg in argv[1:]
    ):
        raise OSError(f"unsafe argument for cmd shim: {path}")
    return [path, *argv[1:]]


OPENCODE_LOCK_RELATIVE_PATH = Path(".frankenbrain") / "opencode.lock"
"""Gitignored lock file serialising OpenCode across processes (012-R06)."""

DELEGATE_STATE_RELATIVE_DIR = Path(".frankenbrain") / "delegate-state"
"""Gitignored per-task live state files for observability (e.g. Fleet Flow)."""

_SAFE_STATE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _delegate_state_path(repo: Path, task_id: str) -> Path:
    safe = _SAFE_STATE_ID_RE.sub("_", task_id.strip())[:80] or "task"
    return repo / DELEGATE_STATE_RELATIVE_DIR / f"{safe}.json"


def _write_delegate_state(
    repo: Path,
    task: DelegationTask,
    *,
    status: str,
    attempt: int,
    started_at_ms: int,
    reason: str | None = None,
) -> None:
    """Best-effort atomic write of live delegate metadata (never prompts)."""
    provider, _, spec = task.route.partition(":")
    model = spec.partition(":")[0] if spec else ""
    payload = {
        "taskId": task.task_id,
        "provider": provider or task.agent,
        "model": model,
        "route": task.route,
        "agent": task.agent,
        "pid": os.getpid(),
        "parentSessionId": os.environ.get("ORCA_AGENT_SESSION_ID") or None,
        "repo": str(repo),
        "cwd": task.cwd,
        "attempt": attempt,
        "status": status,
        "reason": reason,
        "startedAt": started_at_ms,
        "updatedAt": int(time.time() * 1000),
    }
    try:
        _write_text_atomic(
            _delegate_state_path(repo, task.task_id),
            json.dumps(payload, ensure_ascii=True, indent=2) + "\n",
        )
    except OSError:
        pass


OPENCODE_LOCK_POLL_S = 0.05


class OpenCodeLockTimeout(TimeoutError):
    """Another process held the OpenCode lock past the wait timeout."""

    def __init__(self, path: Path, timeout: float) -> None:
        self.path = path
        self.timeout = timeout
        super().__init__(
            f"Could not acquire the OpenCode lock at {path} within {timeout:g}s. "
            "Another OpenCode process is running."
        )


@contextmanager
def opencode_lock(lock_path: Path, *, timeout: float) -> Iterator[Path]:
    """Hold the cross-process OpenCode lock; always release on exit.

    Reuses the kernel lock primitives of :mod:`src.file_lock` (``msvcrt``
    on Windows, ``fcntl`` on POSIX): the kernel drops the lock if the
    holding process dies. The file is never unlinked, so two processes
    cannot end up locking different inodes. Non-blocking attempts are
    polled until ``timeout`` because blocking flock/msvcrt calls cannot
    be bounded portably.
    """
    if timeout < 0:
        raise ValueError("opencode lock timeout must be non-negative")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                lock_exclusive(descriptor, blocking=False)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise OpenCodeLockTimeout(lock_path, timeout) from exc
                time.sleep(OPENCODE_LOCK_POLL_S)
        try:
            yield lock_path
        finally:
            unlock(descriptor)
    finally:
        os.close(descriptor)


_IS_WINDOWS = os.name == "nt"
CLEANUP_TIMEOUT_S = 2.0
TASKKILL_TIMEOUT_S = 10.0
CleanupOutcome = Literal["verified", "unverifiable", "failed"]


class ProcessTreeKillError(OSError):
    """Cleanup failed or the death of the full tree cannot be verified."""

    def __init__(self, outcome: CleanupOutcome) -> None:
        self.reason = f"cleanup_{outcome}"
        super().__init__(self.reason)


def _close_parent_pipes(process: subprocess.Popen) -> bool:
    """Close every unbuffered parent stream without draining inherited pipes."""
    closed = True
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                closed = False
    return closed


def _kill_and_reap(process: subprocess.Popen) -> None:
    """Bound the fallback to killing/reaping just this process."""
    try:
        process.kill()
        process.wait(timeout=CLEANUP_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        # The caller already reports tree cleanup as failed.
        pass
    finally:
        _close_parent_pipes(process)


def _kill_process_tree(process: subprocess.Popen) -> CleanupOutcome:
    """Attempt tree cleanup; taskkill success cannot prove orphan death."""
    if _IS_WINDOWS:
        killer = None
        try:
            killer = subprocess.Popen(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if killer.wait(timeout=TASKKILL_TIMEOUT_S) == 0:
                return "unverifiable"
        except (OSError, subprocess.SubprocessError):
            if killer is not None:
                _kill_and_reap(killer)
        except BaseException:
            try:
                if killer is not None:
                    _kill_and_reap(killer)
            finally:
                _kill_and_reap(process)
            raise
        process.kill()
        return "failed"
    try:
        # spawn creates a new session: the group ID remains the original PID
        # even when the leader exits before its descendants.
        os.killpg(process.pid, signal.SIGKILL)
        return "verified"
    except ProcessLookupError:
        return "verified"
    except OSError:
        process.kill()
        return "failed"


def _cleanup_process(process: subprocess.Popen) -> CleanupOutcome:
    """Bound reaping and close pipes even when killing or waiting fails."""
    outcome: CleanupOutcome = "failed"
    try:
        outcome = _kill_process_tree(process)
        process.wait(timeout=CLEANUP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        if outcome == "verified":
            outcome = "unverifiable"
    except (OSError, subprocess.SubprocessError):
        outcome = "failed"
    finally:
        closed = _close_parent_pipes(process)
    return outcome if closed else "failed"


def _pipe_options(
    options: dict[str, Any], input_data: Any, capture: bool, stack: ExitStack
) -> dict[str, Any]:
    """Use binary files so inherited handles cannot block pipe reader/writer threads."""
    if input_data is not None and "stdin" in options:
        raise ValueError("stdin and input arguments may not both be used")
    if capture and ("stdout" in options or "stderr" in options):
        raise ValueError("stdout and stderr may not be used with capture_output")
    streams: dict[str, Any] = {}
    if input_data is not None:
        stdin = stack.enter_context(tempfile.TemporaryFile())
        stdin.write(input_data)
        stdin.seek(0)
        streams["stdin"] = stdin
    elif "stdin" not in options:
        # 012-R04: keep stdin closed for non-stdin / background routes.
        streams["stdin"] = subprocess.DEVNULL
    if capture:
        streams = {
            **streams,
            "stdout": stack.enter_context(tempfile.TemporaryFile()),
            "stderr": stack.enter_context(tempfile.TemporaryFile()),
        }
    return {**options, **streams, "bufsize": 0}


def _decode_output(value: bytes | None, encoding: str, errors: str) -> str | None:
    if value is None:
        return None
    return value.decode(encoding, errors).replace("\r\n", "\n").replace("\r", "\n")


def _run_bounded(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """Avoid buffered-reader locks and all implicit Popen context waits."""
    options = dict(kwargs)
    timeout = options.pop("timeout", None)
    if timeout is None:
        timeout = DEFAULT_TIMEOUT_S
    check = options.pop("check", False)
    input_data = options.pop("input", None)
    capture = options.pop("capture_output", False)
    text = options.pop("text", False)
    text = options.pop("universal_newlines", False) or text
    encoding = options.pop("encoding", None)
    errors = options.pop("errors", None) or "replace"
    text = text or encoding is not None
    if text and input_data is not None:
        input_data = input_data.replace("\n", os.linesep).encode(
            encoding or "utf-8", errors
        )
    with ExitStack() as stack:
        popen_options = _pipe_options(options, input_data, capture, stack)
        process = subprocess.Popen(command, **popen_options)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except BaseException as error:
            outcome = _cleanup_process(process)
            if isinstance(error, subprocess.TimeoutExpired) and outcome != "verified":
                raise ProcessTreeKillError(outcome) from error
            raise
        if not _close_parent_pipes(process):
            raise OSError("failed to close parent streams")
        if capture:
            popen_options["stdout"].seek(0)
            popen_options["stderr"].seek(0)
            stdout = popen_options["stdout"].read()
            stderr = popen_options["stderr"].read()
    if text:
        stdout = _decode_output(stdout, encoding or "utf-8", errors)
        stderr = _decode_output(stderr, encoding or "utf-8", errors)
    done = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
    if check:
        done.check_returncode()
    return done


def spawn(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """Run a resolved argv with bounded waits and explicit tree cleanup."""
    options = dict(kwargs)
    if _IS_WINDOWS:
        options["creationflags"] = options.get("creationflags", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    else:
        options["start_new_session"] = True
    launcher = shutil.which(command[0]) if _IS_WINDOWS else None
    if (
        command[0] == "muse"
        and launcher
        and launcher.lower().endswith((".cmd", ".bat"))
    ):
        with tempfile.TemporaryDirectory(prefix="fbk-muse-") as prompt_dir:
            prompt_path = Path(prompt_dir) / "prompt.txt"
            prompt_path.write_text(command[-1], encoding="utf-8")
            safe_command = [*command[:-2], "--prompt-file", str(prompt_path)]
            return _run_bounded(
                resolve_launcher(safe_command, windows=_IS_WINDOWS), **options
            )
    return _run_bounded(resolve_launcher(command, windows=_IS_WINDOWS), **options)


@dataclass(frozen=True)
class DispatchResult:
    status: Literal["ok", "blocked", "failed", "no_go", "budget_exceeded"]
    attempts: int
    records: tuple[DispatchRecord, ...]
    output: str | None
    reason: str


def _reported_tokens(stdout: str | None) -> int | None:
    try:
        usage = json.loads(stdout or "").get("usage")
        return int(usage["input_tokens"]) + int(usage["output_tokens"])
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def _classify_agy_output(stdout: str) -> Literal["ok", "malformed"]:
    try:
        data = json.loads(stdout)
    except ValueError:
        return "malformed"
    if not isinstance(data, dict) or data.get("status") != "SUCCESS":
        return "malformed"
    response = data.get("response")
    if not isinstance(response, str) or not response.strip():
        return "malformed"
    return "ok"


def _extract_text(stdout: str, result_key: str = "result") -> str:
    try:
        data = json.loads(stdout)
    except ValueError:
        return stdout
    if isinstance(data, dict) and isinstance(data.get(result_key), str):
        return data[result_key]
    return stdout


def _extract_muse_text(stdout: str) -> str | None:
    """Read the final answer from Muse JSONL; refuse missing or error results."""
    answer = None
    deltas: list[str] = []
    try:
        for line in stdout.splitlines():
            if not line.strip():
                continue
            event = json.loads(line)
            if not isinstance(event, dict):
                return None
            if event.get("type") == "result":
                if event.get("is_error") is True:
                    return None
                answer = event.get("result")
            elif event.get("payload_type") == "run.output.delta":
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    return None
                delta = payload.get("delta", payload.get("text"))
                if not isinstance(delta, str):
                    return None
                deltas.append(delta)
            elif event.get("payload_type") == "run.terminal.completed":
                payload = event.get("payload")
                if not isinstance(payload, dict):
                    return None
                if payload.get("terminal") != "completed" or payload.get("reason"):
                    return None
                answer = payload.get("text")
                if answer is None or (isinstance(answer, str) and not answer.strip()):
                    answer = "".join(deltas)
                deltas = []
            elif str(event.get("payload_type", "")).startswith("run.terminal."):
                return None
    except ValueError:
        return None
    return answer if isinstance(answer, str) and answer.strip() else None


def _write_text_atomic(dest: Path, text: str) -> None:
    """Write ``text`` (UTF-8) to ``dest`` via a same-dir temp file and ``os.replace``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _dest_allowed(dest: Path, roots: Iterable[Path]) -> bool:
    """True if ``dest`` stays inside one of ``roots`` after symlink resolution.

    Refuses an existing symlink at ``dest`` (or a dangling one in its parent
    chain). The deepest existing ancestor is resolved and the not-yet-created
    tail appended, so a parent symlink escaping the roots is caught.
    """
    lexical = Path(os.path.abspath(dest))
    if lexical.is_symlink():
        return False
    ancestor, tail = lexical, []
    while not ancestor.exists():
        if ancestor.is_symlink() or ancestor == ancestor.parent:
            return False  # dangling symlink in the chain
        tail.append(ancestor.name)
        ancestor = ancestor.parent
    resolved = ancestor.resolve().joinpath(*reversed(tail))
    return any(resolved.is_relative_to(root.resolve()) for root in roots)


def dispatch(
    task: DelegationTask,
    *,
    allowlist: Iterable[str],
    run: Callable[..., Any],
    policy: FallbackPolicy = FallbackPolicy(),
    budget: Budget,
    log_path: Path,
    doc_type: str | None = None,
    require_citations: bool = False,
    dest: Path | None = None,
    startup_timeout_s: int | None = None,
    timeout_s: int | None = None,
    executor_available: bool = True,
    opencode_lock_timeout_s: float | None = None,
) -> DispatchResult:
    """Run ``task`` with bounded retries, budget and per-attempt logging.

    An ``opencode:`` attempt runs under the cross-process OpenCode lock
    (012-R06), acquired before launch and released on every outcome.
    ``opencode_lock_timeout_s`` bounds the wait for that lock; the
    default waits up to the attempt's own execution timeout, after
    which the attempt fails as ``opencode_lock_timeout`` without
    launching anything.
    """
    total_timeout_s = (
        timeout_s
        if timeout_s is not None
        else startup_timeout_s if startup_timeout_s is not None else DEFAULT_TIMEOUT_S
    )
    if total_timeout_s < 1:
        raise ValueError("timeout must be positive")
    lock_timeout_s = (
        float(total_timeout_s)
        if opencode_lock_timeout_s is None
        else opencode_lock_timeout_s
    )
    if lock_timeout_s < 0:
        raise ValueError("opencode lock timeout must be non-negative")
    paths = [str(a) for a in allowlist]
    records: list[DispatchRecord] = []

    def log(record: DispatchRecord) -> None:
        records.append(record)
        record.append_jsonl(log_path)

    def result(status, output, reason) -> DispatchResult:
        if state_repo is not None:
            final_state = "done" if status == "ok" else "failed"
            _write_delegate_state(
                state_repo,
                state_task,
                status=final_state,
                attempt=max(attempt, 1),
                started_at_ms=started_at_ms,
                reason=reason,
            )
        return DispatchResult(status, len(records), tuple(records), output, reason)

    state_repo: Path | None = None
    state_task: DelegationTask = task
    started_at_ms = int(time.time() * 1000)
    attempt = 0

    gate = preference_gate(task, allowlist=paths, executor_available=executor_available)
    if gate.status != "dispatch":
        log(gate.record)
        return result("blocked", None, gate.reason)

    try:
        initial_cwd, _ = check_scope(task.cwd, task.repo, paths)
        build_command(task, initial_cwd)
    except (ScopeError, ValueError) as error:
        reason = (
            error.reason if isinstance(error, ScopeError) else f"invalid_task: {error}"
        )
        log(replace(gate.record, reason=reason))
        return result("blocked", None, reason)

    if dest is not None:
        try:
            _, real_repo = check_scope(task.cwd, task.repo, paths)
        except ScopeError as error:
            log(replace(gate.record, reason=error.reason))
            return result("blocked", None, error.reason)
        roots = (real_repo, CORE / ".frankenbrain" / "delegate-out")
        if not _dest_allowed(dest, roots):
            log(replace(gate.record, reason="dest_not_allowed"))
            return result("blocked", None, "dest_not_allowed")

    cap = policy.max_attempts + len(policy.alt_routes)
    current, used, attempt = task, (task.route,), 0
    estimate = estimate_tokens(task.prompt)
    while True:
        attempt += 1
        if attempt > cap:
            return result("failed", None, "attempt_cap_reached")
        if budget.would_exceed(estimate):
            reason = "budget_exceeded_before_launch"
            log(
                replace(
                    gate.record, route=current.route, reason=reason, attempt=attempt
                )
            )
            return result("budget_exceeded", None, reason)
        started = time.monotonic()
        stdout, stderr, code, timed_out = "", "", None, False
        try:
            real_cwd, real_repo = check_scope(current.cwd, current.repo, paths)
            state_repo = real_repo
            state_task = current
            _write_delegate_state(
                real_repo,
                current,
                status="running",
                attempt=attempt,
                started_at_ms=started_at_ms,
            )
            extra = (
                {"input": current.prompt}
                if current.route.startswith(STDIN_ROUTES)
                else {}
            )

            def launch() -> Any:
                return guarded_run(
                    run,
                    build_command(current, real_cwd),
                    cwd=current.cwd,
                    repo=current.repo,
                    allowlist=paths,
                    timeout=total_timeout_s,
                    capture_output=True,
                    text=True,
                    **extra,
                )

            if current.route.startswith("opencode:"):
                lock_path = real_repo / OPENCODE_LOCK_RELATIVE_PATH
                try:
                    with opencode_lock(lock_path, timeout=lock_timeout_s):
                        done = launch()
                except OpenCodeLockTimeout:
                    log(
                        replace(
                            gate.record,
                            route=current.route,
                            reason="opencode_lock_timeout",
                            duration_s=round(time.monotonic() - started, 3),
                            attempt=attempt,
                        )
                    )
                    return result("failed", None, "opencode_lock_timeout")
            else:
                done = launch()
            stdout, stderr, code = done.stdout or "", done.stderr or "", done.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
        except ProcessTreeKillError as error:
            log(
                replace(
                    gate.record,
                    route=current.route,
                    reason=error.reason,
                    exit_status="timeout",
                    duration_s=round(time.monotonic() - started, 3),
                    attempt=attempt,
                )
            )
            return result("failed", None, error.reason)
        except ScopeError as error:
            log(replace(gate.record, route=current.route, reason=error.reason))
            return result("blocked", None, error.reason)
        except OSError:
            log(
                replace(
                    gate.record,
                    route=current.route,
                    reason="spawn_error",
                    duration_s=round(time.monotonic() - started, 3),
                    attempt=attempt,
                )
            )
            return result("failed", None, "spawn_error")
        # Claude/opencode/agy are launched with JSON output; `codex exec`
        # prints its final message as plain text, so it is not JSON-checked,
        # but it still must be non-empty and not an error payload.
        json_out = code == 0 and current.route.startswith(JSON_OUTPUT_ROUTES)
        kind = classify_failure(code, stderr, timed_out, stdout if json_out else None)
        if kind == "ok" and current.route.startswith("codex:"):
            kind = classify_plain_output(stdout)
        if kind == "ok" and current.route.startswith("agy:"):
            kind = _classify_agy_output(stdout)
        if kind == "ok" and current.route.startswith("muse:"):
            kind = "ok" if _extract_muse_text(stdout) is not None else "malformed"
        reported = _reported_tokens(stdout)
        budget = budget.charge(estimate, reported, failed=kind != "ok")
        action = next_action(kind, attempt, policy, used) if kind != "ok" else None
        reason = kind if action is None else f"{kind}/{action.kind}: {action.reason}"
        log(
            replace(
                gate.record,
                route=current.route,
                reason=reason,
                exit_status="timeout" if timed_out else code,
                duration_s=round(time.monotonic() - started, 3),
                tokens=budget.charges[-1][0],
                tokens_estimated=reported is None,
                attempt=attempt,
            )
        )
        if action is None:
            break
        if action.kind == "stop":
            return result("failed", None, reason)
        if action.kind == "switch_route":
            candidate = replace(current, route=action.route)
            try:
                build_command(candidate, real_cwd)
            except ValueError as exc:
                return result("blocked", None, f"incompatible_fallback_route: {exc}")
            current = candidate
            used += (action.route,)

    result_key = "response" if current.route.startswith("agy:") else "result"
    text = (
        _extract_muse_text(stdout)
        if current.route.startswith("muse:")
        else _extract_text(stdout, result_key)
    )
    if doc_type is not None:
        if dest is not None:
            verdict = persist_if_valid(text, dest, doc_type, require_citations, attempt)
        else:
            verdict = validate_output(text, doc_type, require_citations, attempt)
        if not verdict.ok:
            return result("no_go", None, "no_go: " + ", ".join(verdict.errors))
    elif dest is not None:
        _write_text_atomic(dest, text)
    return result("ok", text, "ok")


# --- CLI --------------------------------------------------------------------

CORE = Path(__file__).resolve().parents[1]
EXIT_CODES = {"ok": 0, "blocked": 3, "failed": 4, "no_go": 5, "budget_exceeded": 6}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="fbk-delegate", description=__doc__)
    p.add_argument("--task-id", required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--prompt")
    group.add_argument("--prompt-file")
    p.add_argument("--repo", required=True)
    p.add_argument("--cwd", required=True)
    p.add_argument("--route", required=True)
    p.add_argument("--budget", type=int, required=True)
    p.add_argument("--max-attempts", type=int, default=2)
    p.add_argument("--alt-route", action="append", default=[])
    p.add_argument("--allow-direct-reason")
    p.add_argument("--doc-type")
    p.add_argument("--require-citations", action="store_true")
    p.add_argument("--dest")
    p.add_argument(
        "--timeout", type=int, help="total execution timeout in seconds (default: 600)"
    )
    p.add_argument("--startup-timeout", type=int, help="legacy alias for --timeout")
    p.add_argument("--log", default=str(CORE / ".frankenbrain/delegate.jsonl"))
    return p


def _emit(
    status: str, attempts: int, reason: str, route: str, output: str | None = None
) -> int:
    summary = {"status": status, "attempts": attempts, "reason": reason, "route": route}
    if output is not None:
        summary["output"] = output
    print(json.dumps(summary))
    return EXIT_CODES[status]


_ROUTE_SPEC = r"[A-Za-z0-9][A-Za-z0-9._/-]*(:[A-Za-z0-9][A-Za-z0-9._-]*)?"
_MUSE_ROUTE_SPEC = (
    r"[A-Za-z0-9][A-Za-z0-9._/-]*"
    r"(:none|:minimal|:low|:medium|:high|:xhigh|:max|:ultra)?"
)
_ROUTE_RE = re.compile(
    rf"^((claude|codex|opencode|agy):{_ROUTE_SPEC}|muse:{_MUSE_ROUTE_SPEC})$"
)
_MIN_ALLOW_PARTS = 3  # "/", "mnt", "a": rejects "/" and one-level roots


def _config_path() -> Path | None:
    """Trusted config path: FBK_DELEGATE_CONFIG only if inside CORE, else default."""
    env = os.environ.get("FBK_DELEGATE_CONFIG")
    if not env:
        return CORE / "config/delegate.toml"
    resolved = Path(env).resolve()
    return resolved if resolved.is_relative_to(CORE.resolve()) else None


def _valid_allow_entry(entry: Any) -> bool:
    if not isinstance(entry, str) or not os.path.isabs(entry):
        return False
    path = Path(entry)
    if str(path.resolve()) != entry or len(path.parts) < _MIN_ALLOW_PARTS:
        return False
    # Never an ancestor of (or equal to) the user's home or CORE's parent.
    guarded = (Path.home().resolve(), CORE.resolve().parent)
    return not any(g.is_relative_to(path) for g in guarded)


def _validate_config(
    config: dict[str, Any], *, windows: bool = os.name == "nt"
) -> tuple[list[str], list[str]]:
    # Windows reads [windows].allowlist when present (POSIX paths cannot match
    # there); POSIX ignores that table. Same fail-closed validation either way.
    scope = config.get("windows", config) if windows else config
    if not isinstance(scope, dict):
        raise ValueError("config types")
    allowlist, alt = scope.get("allowlist"), config.get("alt_routes", [])
    if not isinstance(allowlist, list) or not isinstance(alt, list):
        raise ValueError("config types")
    if not allowlist or not all(_valid_allow_entry(a) for a in allowlist):
        raise ValueError("allowlist")
    if not all(isinstance(r, str) and _ROUTE_RE.match(r) for r in alt):
        raise ValueError("alt_routes")
    return allowlist, alt


def main(argv: list[str] | None = None, *, run: Callable[..., Any] = spawn) -> int:
    args = _parser().parse_args(argv)
    if args.max_attempts < 1:
        return _emit("blocked", 0, "invalid_input: max_attempts", args.route)
    config_path = _config_path()
    if config_path is None:
        return _emit("blocked", 0, "config_untrusted", args.route)
    try:
        with open(config_path, "rb") as handle:
            config = tomllib.load(handle)
    except OSError:
        return _emit("blocked", 0, "config_missing", args.route)
    except tomllib.TOMLDecodeError:
        return _emit("blocked", 0, "config_invalid", args.route)
    try:
        allowlist, alt_routes = _validate_config(config)
    except ValueError:
        return _emit("blocked", 0, "config_invalid", args.route)
    if any(r not in alt_routes for r in args.alt_route):
        return _emit("blocked", 0, "alt_route_not_authorized", args.route)
    prompt = args.prompt
    if prompt is None:
        try:
            prompt = Path(args.prompt_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            reason = f"invalid_input: prompt_file ({type(error).__name__})"
            return _emit("blocked", 0, reason, args.route)
    agent = args.route.partition(":")[0]
    task = DelegationTask(
        task_id=args.task_id,
        prompt=prompt,
        repo=args.repo,
        cwd=args.cwd,
        agent=agent,
        route=args.route,
        allow_direct=bool(args.allow_direct_reason),
        allow_direct_reason=args.allow_direct_reason,
    )
    policy = FallbackPolicy(
        max_attempts=args.max_attempts,
        alt_routes=tuple(args.alt_route or alt_routes),
    )
    try:
        outcome = dispatch(
            task,
            allowlist=allowlist,
            run=run,
            policy=policy,
            budget=Budget(args.budget),
            log_path=Path(args.log),
            doc_type=args.doc_type,
            require_citations=args.require_citations,
            dest=Path(args.dest) if args.dest else None,
            startup_timeout_s=args.startup_timeout,
            timeout_s=args.timeout,
        )
    except ValueError as error:
        return _emit("blocked", 0, f"invalid_input: {error}", args.route)
    except OSError as error:
        return _emit("failed", 0, f"io_error: {type(error).__name__}", args.route)
    return _emit(
        outcome.status,
        outcome.attempts,
        outcome.reason,
        args.route,
        outcome.output if args.dest is None else None,
    )


if __name__ == "__main__":
    raise SystemExit(main())
