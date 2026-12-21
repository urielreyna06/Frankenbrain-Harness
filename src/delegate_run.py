"""D049 P1: ejecutar un delegado y guardar sus artefactos por item y etapa.

``--profile`` es una etiqueta, sin defaults por proveedor (P2). La ruta es
explícita. Configuración, scope, intentos, presupuesto y ejecución pertenecen
al despacho existente. No crea terminales ni conecta hooks.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

from src import delegate_dispatch as dd

CORE = Path(__file__).resolve().parents[1]
ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
RESERVED_IDS = frozenset(
    {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
    | {f"{prefix}{number}" for prefix in ("COM", "LPT") for number in range(1, 10)}
)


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
        required=True,
        help="ruta explícita del despacho; sin perfiles de proveedor",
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
    if candidate.resolve() != candidate:
        raise ValueError("path_redirected")
    return candidate


def _configuration() -> tuple[list[str], list[str]]:
    path = dd._config_path()
    if path is None:
        raise ValueError("config_untrusted")
    try:
        with path.open("rb") as handle:
            return dd._validate_config(tomllib.load(handle))
    except OSError as error:
        raise ValueError("config_missing") from error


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
    task = dd.DelegationTask(
        task_id=f"{args.item}:{args.stage}:{args.profile}",
        prompt=prompt,
        repo=str(repo),
        cwd=str(repo),
        agent=args.route.partition(":")[0],
        route=args.route,
    )
    if not dd._ROUTE_RE.fullmatch(args.route):
        raise ValueError("invalid_route")
    dd.build_command(task, repo)  # Valida también esfuerzos; no ejecuta nada.
    directory = _confined(repo, repo / ".frankenbrain" / "runs" / args.item)
    stem = f"{args.stage}-{args.profile}"
    paths = {
        name: _confined(repo, directory / (stem + suffix))
        for name, suffix in (("dest", ".md"), ("log", ".jsonl"), ("result", ".json"))
    }
    if any(path.exists() and not path.is_file() for path in paths.values()):
        raise ValueError("artifact_not_file")
    directory.mkdir(parents=True, exist_ok=True)
    for path in paths.values():
        _confined(repo, path)
    return task, {
        "paths": paths,
        "allowlist": allowlist,
        "policy": dd.FallbackPolicy(args.max_attempts, tuple(alternatives)),
    }


def _summary(
    args: argparse.Namespace, status: str, attempts: int, reason: str, **extra
) -> dict:
    return {
        "item": args.item,
        "stage": args.stage,
        "profile": args.profile,
        "route": args.route,
        "status": status,
        "attempts": attempts,
        "reason": reason,
        **extra,
    }


def _execute(args: argparse.Namespace, task: dd.DelegationTask, prepared: dict) -> dict:
    paths = prepared["paths"]
    model = args.route.split(":")[1]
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
        result = _summary(args, outcome.status, outcome.attempts, outcome.reason)
    except ValueError as error:
        result = _summary(args, "blocked", 0, f"invalid_input: {error}")
    except OSError as error:
        result = _summary(args, "failed", 0, f"io_error: {type(error).__name__}")
    print(f"{prefix} {result['status']}", file=sys.stderr)
    return {
        **result,
        "log_prefix": prefix,
        "dest": str(paths["dest"]),
        "log": str(paths["log"]),
    }


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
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
