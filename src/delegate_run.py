"""D049 runner: ejecutar un delegado con perfiles, scratch/-f y artefactos por etapa.

Perfiles nombrados (R2, defaults económicos según decision-log 2026-10-26):
  - ``codex-critic``: Codex ``read-only``, esfuerzo ``medium`` por defecto.
  - ``codex-writer``: Codex ``workspace-write``, esfuerzo ``medium`` por defecto.
  - ``deepseek-plan``: OpenCode ``--agent plan`` sin variante explícita, en scratch.
  - ``muse-review``: Muse ``medium`` (o OpenCode ``--agent muse`` si ``--route opencode:...``).

Un ``--profile`` fuera de la tabla sigue aceptándose como etiqueta libre con
``--route`` explícito (compatibilidad P1). Configuración, scope, lock OpenCode,
kill acotado, intentos y presupuesto pertenecen a ``src.delegate_dispatch``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from src import delegate_dispatch as dd

CORE = Path(__file__).resolve().parents[1]
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
RESERVED_IDS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)}
)


@dataclass(frozen=True)
class DelegateProfile:
    default_route: str
    sandbox: Literal["read-only", "workspace-write"]
    opencode_agent: str | None = None
    use_scratch: bool = False
    lock_read_only: bool = False


PROFILES: dict[str, DelegateProfile] = {
    "codex-critic": DelegateProfile(
        default_route="codex:gpt-6-sol:medium",
        sandbox="read-only",
        lock_read_only=True,
    ),
    "codex-writer": DelegateProfile(
        default_route="codex:gpt-6-sol:medium",
        sandbox="workspace-write",
    ),
    "deepseek-plan": DelegateProfile(
        default_route="opencode:deepseek/deepseek-v3",
        sandbox="workspace-write",
        opencode_agent="plan",
        use_scratch=True,
    ),
    "muse-review": DelegateProfile(
        default_route="muse:muse-wonder-1.0:medium",
        sandbox="workspace-write",
        opencode_agent="muse",
        lock_read_only=False,
    ),
}


def _identifier(value: str) -> str:
    if not ID_PATTERN.fullmatch(value) or value.upper() in RESERVED_IDS:
        raise argparse.ArgumentTypeError(
            "ID inválido: usa 1-64 caracteres ASCII, letras, números, _ o -"
        )
    return value


def _positive(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("se requiere un entero positivo") from error
    if number < 1:
        raise argparse.ArgumentTypeError("se requiere un entero positivo")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="delegate_run", description=__doc__)
    for name in ("item", "stage", "profile"):
        parser.add_argument("--" + name, required=True, type=_identifier)
    parser.add_argument("--brief", required=True, help="archivo UTF-8 dentro del repo")
    parser.add_argument("--repo", default=str(CORE))
    parser.add_argument(
        "--route",
        default=None,
        help="ruta explícita (opcional si --profile es un perfil nombrado de D049)",
    )
    parser.add_argument(
        "--sandbox",
        choices=("read-only", "workspace-write"),
        default=None,
        help="sandbox de Codex (no puede escalar un perfil read-only)",
    )
    parser.add_argument(
        "--attach",
        action="append",
        default=[],
        help="archivo dentro del repo (fuera de vault/) para adjuntar con -f (OpenCode)",
    )
    parser.add_argument(
        "--scratch",
        action="store_true",
        help="ejecutar en directorio scratch acotado dentro de .frankenbrain/runs/<item>/",
    )
    parser.add_argument(
        "--budget",
        required=True,
        type=_positive,
        help="presupuesto de tokens del despacho",
    )
    parser.add_argument(
        "--max-attempts", type=_positive, default=dd.FallbackPolicy().max_attempts
    )
    parser.add_argument("--timeout", type=_positive, default=dd.DEFAULT_TIMEOUT_S)
    parser.add_argument(
        "--orca-terminal",
        action="store_true",
        help="mostrar una instrucción; no abre terminales",
    )
    return parser


def _confined(repo: Path, path: Path) -> Path:
    """Rechazar traversal, ADS y redirecciones antes de leer/escribir."""
    candidate = path if path.is_absolute() else repo / path
    if ".." in candidate.parts or not candidate.is_relative_to(repo):
        raise ValueError("path_outside_repo")
    if any(":" in part for part in candidate.relative_to(repo).parts):
        raise ValueError("invalid_path")
    # Windows answers with the \\?\ form of the same drive path while another
    # delegate is creating the directory; that is not a redirection.
    resolved = re.sub(r"^\\\\\?\\(?=[A-Za-z]:)", "", str(candidate.resolve()))
    if Path(resolved) != candidate:
        raise ValueError("path_redirected")
    return candidate


def _is_under_vault(repo: Path, path: Path) -> bool:
    rel = path.relative_to(repo)
    return bool(rel.parts) and rel.parts[0].lower() == "vault"


def _configuration() -> tuple[list[str], list[str]]:
    path = dd._config_path()
    if path is None:
        raise ValueError("config_untrusted")
    try:
        with path.open("rb") as handle:
            return dd._validate_config(tomllib.load(handle))
    except OSError as error:
        raise ValueError("config_missing") from error


def _resolve_profile_settings(
    args: argparse.Namespace,
) -> tuple[str, Literal["read-only", "workspace-write"], str | None, bool]:
    spec = PROFILES.get(args.profile)
    route = args.route
    if route is None:
        if spec is None:
            raise ValueError("route_required")
        route = spec.default_route

    sandbox: Literal["read-only", "workspace-write"] = (
        spec.sandbox if spec is not None else "workspace-write"
    )
    if args.sandbox is not None:
        if spec is not None and spec.lock_read_only and args.sandbox != "read-only":
            raise ValueError("profile_read_only")
        sandbox = args.sandbox

    route_kind = route.partition(":")[0]
    opencode_agent = (
        spec.opencode_agent if (spec is not None and route_kind == "opencode") else None
    )
    use_scratch = bool(args.scratch or (spec is not None and spec.use_scratch))
    return route, sandbox, opencode_agent, use_scratch


def _prepare(args: argparse.Namespace) -> tuple[dd.DelegationTask, dict]:
    repo = Path(args.repo).resolve(strict=True)
    allowlist, alternatives = _configuration()
    dd.check_scope(repo, repo, allowlist)
    brief = _confined(repo, Path(args.brief))
    if not brief.is_file():
        raise ValueError("brief_not_file")
    prompt = _confined(repo, brief).read_text(encoding="utf-8")
    if not prompt.strip():
        raise ValueError("brief_empty")

    route, sandbox, opencode_agent, use_scratch = _resolve_profile_settings(args)
    if not dd._ROUTE_RE.fullmatch(route):
        raise ValueError("invalid_route")

    attached: list[str] = []
    for raw_attach in args.attach:
        target = _confined(repo, Path(raw_attach))
        if _is_under_vault(repo, target):
            raise ValueError("attach_in_vault_forbidden")
        if not target.is_file():
            raise ValueError("attach_not_file")
        attached.append(str(target))

    directory = _confined(repo, repo / ".frankenbrain" / "runs" / args.item)
    stem = f"{args.stage}-{args.profile}"
    paths = {
        name: _confined(repo, directory / (stem + suffix))
        for name, suffix in (("dest", ".md"), ("log", ".jsonl"), ("result", ".json"))
    }
    if any(path.exists() and not path.is_file() for path in paths.values()):
        raise ValueError("artifact_not_file")

    cwd = repo
    if use_scratch:
        scratch_dir = _confined(repo, directory / f"scratch-{stem}")
        if scratch_dir.exists() and not scratch_dir.is_dir():
            raise ValueError("scratch_not_dir")
        cwd = scratch_dir

    task = dd.DelegationTask(
        task_id=f"{args.item}:{args.stage}:{args.profile}",
        prompt=prompt,
        repo=str(repo),
        cwd=str(cwd),
        agent=route.partition(":")[0],
        route=route,
        sandbox=sandbox,
        opencode_agent=opencode_agent,
        attach=tuple(attached),
    )
    dd.build_command(task, cwd)  # Valida también esfuerzos, sandbox y -f; no ejecuta.

    compatible_alts: list[str] = []
    for alt in alternatives:
        try:
            dd.build_command(replace(task, route=alt), cwd)
        except ValueError:
            continue
        compatible_alts.append(alt)

    directory.mkdir(parents=True, exist_ok=True)
    if use_scratch:
        cwd.mkdir(parents=True, exist_ok=True)
        _confined(repo, cwd)
    for path in paths.values():
        _confined(repo, path)
    return task, {
        "paths": paths,
        "allowlist": allowlist,
        "policy": dd.FallbackPolicy(args.max_attempts, tuple(compatible_alts)),
        "route": route,
    }


def _summary(
    args: argparse.Namespace,
    status: str,
    attempts: int,
    reason: str,
    *,
    route: str | None = None,
    **extra,
) -> dict:
    return {
        "item": args.item,
        "stage": args.stage,
        "profile": args.profile,
        "route": route if route is not None else args.route,
        "status": status,
        "attempts": attempts,
        "reason": reason,
        **extra,
    }


def _execute(args: argparse.Namespace, task: dd.DelegationTask, prepared: dict) -> dict:
    paths = prepared["paths"]
    route = prepared["route"]
    model = route.split(":")[1]
    prefix = f"[{args.item} · {args.stage} · {args.profile} · {model}]"
    print(f"{prefix} inicio", file=sys.stderr)
    if args.orca_terminal:
        print(
            f"Orca: abre una terminal opcional y sigue el log {paths['log']}",
            file=sys.stderr,
        )
    try:
        outcome = dd.dispatch(
            task,
            allowlist=prepared["allowlist"],
            run=dd.spawn,
            policy=prepared["policy"],
            budget=dd.Budget(args.budget),
            log_path=_confined(Path(task.repo), paths["log"]),
            dest=_confined(Path(task.repo), paths["dest"]),
            timeout_s=args.timeout,
        )
        result = _summary(
            args, outcome.status, outcome.attempts, outcome.reason, route=route
        )
    except ValueError as error:
        result = _summary(args, "blocked", 0, f"invalid_input: {error}", route=route)
    except OSError as error:
        result = _summary(
            args, "failed", 0, f"io_error: {type(error).__name__}", route=route
        )
    print(f"{prefix} {result['status']}", file=sys.stderr)
    return {
        **result,
        "log_prefix": prefix,
        "dest": str(paths["dest"]),
        "log": str(paths["log"]),
        "cwd": task.cwd,
        "sandbox": task.sandbox,
    }


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.route is None and args.profile not in PROFILES:
        parser.error("the following arguments are required: --route")
    try:
        task, prepared = _prepare(args)
    except (ValueError, OSError, RuntimeError) as error:
        result = _summary(args, "blocked", 0, f"invalid_input: {error}")
    else:
        result = _execute(args, task, prepared)
        try:
            path = _confined(Path(task.repo), prepared["paths"]["result"])
            dd._write_text_atomic(path, json.dumps(result, ensure_ascii=True) + "\n")
        except (ValueError, OSError, RuntimeError) as error:
            result = {
                **result,
                "status": "failed",
                "reason": f"result_write_error: {type(error).__name__}",
            }
    print(json.dumps(result, ensure_ascii=True))
    return dd.EXIT_CODES[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
