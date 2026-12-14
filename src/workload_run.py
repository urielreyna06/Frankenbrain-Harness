"""Run one attended Claude prompt with a preselected workload route.

Child-environment channels (patchright IP-5): the allowlist in
``_CHILD_ENV_ALLOW`` covers only the environment of the two subprocess
launches, ``_execute_claude`` and ``_verify``, both built by ``_child_env``
through ``build_child_env``. Channels outside the allowlist: the prompt text
sent via stdin (``input=prompt`` in ``_execute_claude``), the child
stdout/stderr printed back in ``_execute_claude`` and ``_verify``, and the
``.frankenbrain/workload-runs.jsonl`` event written by ``append_event``.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from src.child_env import build_child_env
from src.file_lock import lock_exclusive, unlock
from src.workload_router import LEVELS, RouteDecision, classify, read_prompt

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / ".frankenbrain/workload-runs.jsonl"
Run = Callable[..., subprocess.CompletedProcess]
DEFAULT_MODEL_TIMEOUT = 600
DEFAULT_VERIFY_TIMEOUT = 300
_CHILD_ENV_ALLOW = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "OS",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "HOME",
    "USERNAME",
    "USERDOMAIN",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "LANG",
    "TERM",
)
_CHILD_ENV_REQUIRED = ("PATH",)


def append_event(event: dict) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    if not LOG.parent.resolve().is_relative_to(ROOT):
        raise ValueError("El log debe quedar dentro del core")
    flags = os.O_WRONLY | os.O_APPEND
    if hasattr(os, "O_NOFOLLOW"):
        fd = os.open(LOG, flags | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    else:
        # Exclusive creation never follows a dangling link. Opening an existing
        # file without O_CREAT cannot create a link's target before validation.
        try:
            fd = os.open(LOG, flags | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            fd = os.open(LOG, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        if not hasattr(os, "O_NOFOLLOW"):
            path_stat = LOG.lstat()
            if stat.S_ISLNK(path_stat.st_mode) or not os.path.samestat(
                path_stat, os.fstat(stream.fileno())
            ):
                raise OSError("El log no puede ser un enlace ni cambiar al abrirlo")
        if hasattr(os, "fchmod"):
            os.fchmod(stream.fileno(), 0o600)
        lock_exclusive(stream.fileno())
        try:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        finally:
            unlock(stream.fileno())


def _confirm(message: str) -> bool:
    if not sys.stdin.isatty():
        return False
    return input(message).strip().lower() in {"s", "sí", "si"}


def _child_env() -> dict[str, str]:
    # bin/fbk-work adds the core to PYTHONPATH for this Python process only;
    # PYTHONPATH is not in the allowlist, so it never reaches the child.
    return build_child_env(_CHILD_ENV_ALLOW, os.environ, _CHILD_ENV_REQUIRED)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt-file", type=Path, required=True)
    parser.add_argument("--files", type=int)
    parser.add_argument("--signals", default="{}", help="JSON de señales observadas")
    parser.add_argument("--level", choices=LEVELS)
    parser.add_argument(
        "--yes", action="store_true", help="confirmación explícita previa"
    )
    parser.add_argument("--timeout", type=int, default=DEFAULT_MODEL_TIMEOUT)
    parser.add_argument("--verify-timeout", type=int, default=DEFAULT_VERIFY_TIMEOUT)
    parser.add_argument(
        "--verify", nargs=argparse.REMAINDER, help="argv de verificación"
    )
    return parser


def _execute_claude(
    prompt: str,
    route: RouteDecision,
    run: Run,
    timeout: int,
    cwd: Path | None = None,
) -> tuple[subprocess.CompletedProcess | None, dict, str | None]:
    command = [
        "claude",
        "--model",
        route.model,
        "--effort",
        route.effort,
        "-p",
        "--output-format",
        "json",
    ]
    try:
        result = run(
            command,
            cwd=cwd or ROOT,
            env=_child_env(),
            input=prompt,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        error = f"Claude excedió el tiempo de {timeout} s"
        print(f"fbk-work: {error}", file=sys.stderr)
        return subprocess.CompletedProcess(command, 124, "", error), {}, error
    except OSError as failure:
        print(f"fbk-work: {failure}", file=sys.stderr)
        return None, {}, str(failure)
    try:
        decoded = json.loads(result.stdout) if result.stdout else {}
    except json.JSONDecodeError:
        decoded = {}
    payload = decoded if isinstance(decoded, dict) else {}
    if result.stdout:
        print(payload.get("result", result.stdout))
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    error = None
    if result.returncode:
        error = result.stderr[-2000:] or f"Claude exit {result.returncode}"
    elif payload.get("is_error") is True:
        error = "Claude reported is_error"
    return result, payload, error


def _verify(
    command: list[str] | None, run: Run, timeout: int, cwd: Path | None = None
) -> tuple[subprocess.CompletedProcess | None, str | None]:
    if not command:
        return None, None
    try:
        result = run(
            command,
            cwd=cwd or ROOT,
            env=_child_env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        error = f"Verificación excedió el tiempo de {timeout} s"
        print(f"fbk-work: {error}", file=sys.stderr)
        return subprocess.CompletedProcess(command, 124, "", error), error
    except OSError as failure:
        print(f"fbk-work: {failure}", file=sys.stderr)
        return None, str(failure)
    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr, file=sys.stderr)
    error = result.stderr[-2000:] or f"Verificación exit {result.returncode}"
    return result, error if result.returncode else None


def _exit_code(
    result: subprocess.CompletedProcess | None,
    verify: subprocess.CompletedProcess | None,
    requested_verify: bool,
    payload: dict,
) -> int:
    if result is None:
        return 2
    if result.returncode:
        return result.returncode
    if payload.get("is_error") is True:
        return 1
    if requested_verify and verify is None:
        return 2
    if verify is not None and verify.returncode:
        return verify.returncode
    return 0


def _observed_models(payload: dict) -> list[str]:
    usage = payload.get("modelUsage")
    if not isinstance(usage, dict):
        return []
    models = set()
    for name, details in usage.items():
        if not isinstance(name, str) or not isinstance(details, dict):
            continue
        canonical = details.get("canonicalModel")
        models.add(canonical if isinstance(canonical, str) else name)
    return sorted(models)


def _event(
    route: RouteDecision,
    signals: dict,
    payload: dict,
    result: subprocess.CompletedProcess | None,
    verify: subprocess.CompletedProcess | None,
    error: str | None,
    exit_code: int,
    approved_with_yes: bool,
) -> dict:
    index = LEVELS.index(route.level)
    observed_models = _observed_models(payload)
    model_served = payload.get("model")
    if not isinstance(model_served, str):
        model_served = observed_models[0] if len(observed_models) == 1 else None
    return {
        "run_id": str(uuid4()),
        "time": datetime.now(timezone.utc).isoformat(),
        "input_sha256": route.input_sha256,
        "signals": signals,
        "level": route.level,
        "override": route.override,
        "approved_with_yes": approved_with_yes,
        "evidence": list(route.evidence),
        "escalated_to": LEVELS[min(index + 1, 4)] if exit_code else None,
        "model_requested": route.model,
        "model_served": model_served,
        "models_observed": observed_models,
        "effort": route.effort,
        "phases": list(route.phases),
        "estimated_tokens": route.tokens,
        "usage": payload.get("usage"),
        "delegations": None,
        "exit_code": result.returncode if result is not None else None,
        "verify_exit_code": verify.returncode if verify is not None else None,
        "error": error,
    }


def main(
    argv: list[str] | None = None,
    *,
    run: Run = subprocess.run,
    confirm: Callable[[str], bool] = _confirm,
) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.verify == []:
        parser.error("--verify requiere un comando")
    if args.timeout < 1 or args.verify_timeout < 1:
        parser.error("los tiempos deben ser positivos")
    try:
        prompt = read_prompt(args.prompt_file)
        signals = json.loads(args.signals)
        route = classify(prompt, files=args.files, signals=signals, override=args.level)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as error:
        parser.error(str(error))
    print(
        f"Nivel {route.level} ({'provisional' if route.provisional else 'verificado'}); "
        f"fases {list(route.phases)}; modelo {route.model}; "
        f"thinking {route.effort}; presupuesto ≈{route.tokens} tokens",
        file=sys.stderr,
    )
    if (
        route.requires_confirmation
        and not args.yes
        and not confirm("¿Ejecutar este plan? [s/N] ")
    ):
        return 3
    result, payload, error = _execute_claude(prompt, route, run, args.timeout)
    verify, verify_error = _verify(
        (
            args.verify
            if result is not None
            and result.returncode == 0
            and payload.get("is_error") is not True
            else None
        ),
        run,
        args.verify_timeout,
    )
    code = _exit_code(result, verify, bool(args.verify), payload)
    append_event(
        _event(
            route,
            signals,
            payload,
            result,
            verify,
            verify_error or error,
            code,
            args.yes,
        )
    )
    if code:
        print(
            f"Ruta escalada a {LEVELS[min(LEVELS.index(route.level) + 1, 4)]}; "
            "revisa el fallo antes de reintentar.",
            file=sys.stderr,
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
