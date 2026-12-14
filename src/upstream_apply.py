"""Apply ONE upstream update proposal after explicit approval (spec 015, D046 escalon 3).

Reads the latest ``docs/healthchecks/upstreams/<date>.json`` written by
``upstream_prepare`` and runs the proposal of a single item:
pre-state, backup, official update command, verification and, if anything
fails, rollback. Without ``--approve`` it only prints the plan. Commands run
through ``subprocess`` without a shell; the runner is injectable for tests.
Never scheduled: manual use only.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from src.upstream_prepare import fmt_version, parse_pin, parse_version, proposal

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "docs/healthchecks/upstreams"
REGISTRY = "applied.jsonl"
CMD_TIMEOUT = 600
OUTPUT_LIMIT = 2000

Runner = Callable[[list[str], Path], tuple[int, str]]

BYPASS_RE = re.compile(r"bypass|dangerously|--yes|--force", re.I)
ALLOWED_FORCE = "uv tool install --force"
PIP_EDIT_RE = re.compile(r"^editar (\S+) a (\S+==\S+) y (.+)$")
PROSE_PREFIXES = ("restaurar", "reinstalar", "manual", "actualizador")
CI_PREFIX = "python -m src.local_ci"
ALLOWED_EXES = frozenset(
    {
        "uv",
        "pip",
        "npm",
        "claude",
        "graphify",
        "specify",
        "codex",
        "opencode",
        "orca",
        "ollama",
        "mkdir",
        "cp",
        "python",
        "python3",
        "python.exe",
    }
)
ALLOWED_PYTHON_MODULES = frozenset({"pip", "pytest", "black", "src.local_ci"})
SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
SAFE_PIN_RE = re.compile(r"^[A-Za-z0-9._:/@=+-]{1,128}$")
SAFE_REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
SECRET_PATTERNS = (
    (re.compile(r"(https?://)([^/\s:@]+:[^/\s@]+@)"), r"\1***@"),
    (re.compile(r"(?i)(authorization:\s*(?:bearer|basic)\s+)\S+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bnpm_[A-Za-z0-9_]{10,}\b"), "[REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "[REDACTED]"),
    (
        re.compile(
            r'(?i)("(?:token|password|passwd|secret|api_?key)"\s*:\s*")[^"]+(")'
        ),
        r"\1[REDACTED]\2",
    ),
    (
        re.compile(r"(?i)(token|password|passwd|secret|apikey|api_key)=[^\s&'\"]+"),
        r"\1=[REDACTED]",
    ),
)


def redact_secrets(text: str) -> str:
    """Scrub embedded URL credentials and common tokens from command output."""
    out = text
    for pattern, repl in SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _safe_path(root: Path, raw: str) -> Path:
    """Resolve a relative path strictly inside root; reject absolute or escaping paths."""
    candidate = Path(raw)
    if candidate.is_absolute():
        raise ValueError(f"ruta absoluta rechazada: {raw}")
    base = root.resolve()
    resolved = (base / candidate).resolve()
    if not resolved.is_relative_to(base):
        raise ValueError(f"ruta fuera de la raiz rechazada: {raw}")
    return resolved


def _is_python_exe(exe: str) -> bool:
    name = Path(exe).name.lower()
    py_name = Path(_python()).name.lower()
    return exe == _python() or name in {"python", "python3", "python.exe", py_name}


def _is_allowed_exe(exe: str) -> bool:
    name = Path(exe).name.lower()
    return name in ALLOWED_EXES or _is_python_exe(exe)


def _item_tokens(item_id: str) -> set[str]:
    needle = item_id.lower()
    return {needle, needle.replace("_", "-"), needle.replace("-", "_")}


def _extract_item_version(out: str, item_id: str) -> str:
    """Extract version for item_id from command output (avoid grabbing another plugin's version)."""
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if len(lines) > 1:
        tokens = _item_tokens(item_id)
        for ln in lines:
            if any(tok in ln.lower() for tok in tokens):
                parsed = parse_version(ln)
                if parsed:
                    return fmt_version(parsed)
        return ""
    parsed = parse_version(out)
    return fmt_version(parsed) if parsed else ""


def _version_matches(out: str, item_id: str, expected: str) -> bool:
    """Check expected version in command output; on multi-line listings match item_id too."""
    if not expected:
        return False
    ver_re = re.compile(rf"(?<![0-9.]){re.escape(expected)}(?![0-9.])")
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if len(lines) <= 1:
        return bool(ver_re.search(out))
    tokens = _item_tokens(item_id)
    for ln in lines:
        low = ln.lower()
        if any(tok in low for tok in tokens) and ver_re.search(ln):
            return True
    return False


def default_runner(argv: list[str], cwd: Path) -> tuple[int, str]:
    """Run argv without a shell; return (returncode, combined output)."""
    exe = shutil.which(argv[0]) or argv[0]
    try:
        done = subprocess.run(
            [exe, *argv[1:]],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=CMD_TIMEOUT,
            shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"{type(exc).__name__}: {exc}"
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def has_bypass(command: str) -> bool:
    return bool(BYPASS_RE.search(command.replace(ALLOWED_FORCE, "")))


def _python() -> str:
    return os.environ.get("FRANKENBRAIN_PYTHON") or sys.executable


def _version_cmd(prop: dict) -> str:
    return prop["verify"][0].split("  #")[0].strip()


def _run_step(step: str, runner: Runner, root: Path) -> tuple[int, str]:
    try:
        redirect = None
        if " > " in step:
            step, redirect = (part.strip() for part in step.rsplit(" > ", 1))
        argv = shlex.split(step)
        if not argv:
            return 1, "comando vacio"
        argv = [_python() if tok == "$FRANKENBRAIN_PYTHON" else tok for tok in argv]
        if argv[0] == "python":
            argv[0] = _python()
        if not _is_allowed_exe(argv[0]):
            return 1, f"ejecutable no permitido: {argv[0]}"
        if _is_python_exe(argv[0]):
            if (
                len(argv) < 3
                or argv[1] != "-m"
                or argv[2] not in ALLOWED_PYTHON_MODULES
            ):
                return 1, f"invocacion python no permitida: {' '.join(argv[1:])}"
        if argv[:2] == ["mkdir", "-p"]:
            if len(argv) != 3:
                return 1, "mkdir -p requiere exactamente una ruta"
            _safe_path(root, argv[2]).mkdir(parents=True, exist_ok=True)
            return 0, ""
        if argv[:1] == ["cp"]:
            if len(argv) != 3:
                return 1, "cp requiere origen y destino"
            shutil.copyfile(_safe_path(root, argv[1]), _safe_path(root, argv[2]))
            return 0, ""
        target_redirect = _safe_path(root, redirect) if redirect else None
        code, out = runner(argv, root)
        out = redact_secrets(out)
        if target_redirect is not None:
            target_redirect.write_text(out, encoding="utf-8")
        return code, out
    except (OSError, ValueError) as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def run_command(command: str, runner: Runner, root: Path) -> tuple[int, str]:
    """Run a proposal command: `&&` chain, or the pip 'editar ... y ...' form."""
    edit = PIP_EDIT_RE.match(command)
    log = ""
    if edit:
        try:
            target, spec, command = edit.groups()
            name = spec.split("==")[0]
            path = _safe_path(root, target)
            text = path.read_text(encoding="utf-8")
            text, n = re.subn(
                rf"^{re.escape(name)}==.*$", spec, text, count=1, flags=re.M
            )
            if n == 0:
                return 1, f"{name} no esta en {target}"
            path.write_text(text, encoding="utf-8")
        except (OSError, ValueError) as exc:
            return 1, f"{type(exc).__name__}: {exc}"
    for step in command.split(" && "):
        code, out = _run_step(step, runner, root)
        log += out
        if code != 0:
            return code, log
    return 0, log


def _commands(prop: dict) -> list[str]:
    return [prop["update"], prop["backup"], prop["rollback"], *prop["verify"]]


def _print_plan(item: dict, label: str) -> None:
    prop = item["proposal"]
    print(f"{label}: {item['id']} {item.get('current')} -> {item.get('latest')}")
    print(
        f"  verdict:   {item['verdict']}  flags: {[f['flag'] if isinstance(f, dict) and 'flag' in f else f for f in item.get('flags', [])]}"
    )
    print(f"  pre-state: {_version_cmd(prop)}")
    print(f"  backup:    {prop['backup']}")
    print(f"  update:    {prop['update']}")
    print(f"  verify:    {' | '.join(prop['verify'])}")
    print(f"  rollback:  {prop['rollback']}")


def _refusal(item: dict, accept_flags: bool, report_date: str) -> str | None:
    verdict = item["verdict"]
    if verdict == "revisar" and not accept_flags:
        return "verdict revisar: use --accept-flags tras leer los flags"
    if verdict not in ("lista", "revisar"):
        return f"verdict {verdict}: esta propuesta no se aplica"
    prop = item.get("proposal")
    if not prop:
        return "sin propuesta en el JSON"
    if item.get("mechanism") in ("app", "manual") or prop["mechanism"] in (
        "app",
        "manual",
    ):
        return (
            f"mecanismo {prop['mechanism']}: paso del operador, no se automatiza. "
            f"Hacer a mano: {prop['update']}. Rollback: {prop['rollback']}"
        )
    for command in _commands(prop):
        if has_bypass(command):
            return f"comando con bypass/--force rechazado: {command}"
    latest_raw = str(item.get("latest") or "")
    current_raw = str(item.get("current") or "")
    pin_raw = str(item.get("pin") or current_raw or "")
    repo_raw = str(item.get("repo") or "")
    if latest_raw and not SAFE_VERSION_RE.fullmatch(latest_raw):
        return f"campo latest invalido: {latest_raw}"
    if current_raw and not SAFE_VERSION_RE.fullmatch(current_raw):
        return f"campo current invalido: {current_raw}"
    if pin_raw and not SAFE_PIN_RE.fullmatch(pin_raw):
        return f"campo pin invalido: {pin_raw}"
    if repo_raw and not SAFE_REPO_RE.fullmatch(repo_raw):
        return f"campo repo invalido: {repo_raw}"
    expected_prop = proposal(
        item["id"],
        parse_pin(pin_raw),
        latest_raw,
        repo_raw,
        report_date,
    )
    if prop != expected_prop:
        return "propuesta alterada: no coincide con la generada por upstream_prepare"
    return None


def _apply(item: dict, runner: Runner, root: Path) -> tuple[str, str]:
    prop = item["proposal"]
    kind = prop["mechanism"]
    log = ""
    expected = item.get("latest") or ""
    parsed = parse_version(expected)
    if parsed:
        expected = fmt_version(parsed)
    manifest_cur = item.get("current") or ""
    parsed_cur = parse_version(manifest_cur)
    if parsed_cur:
        manifest_cur = fmt_version(parsed_cur)

    code, pre_out = run_command(_version_cmd(prop), runner, root)
    log += f"[pre-state] {pre_out}\n"
    if code != 0:
        return "abortada", log + "pre-state fallo\n"
    prev_version = _extract_item_version(pre_out, item["id"]) or manifest_cur

    code, out = run_command(prop["backup"], runner, root)
    log += f"[backup] {out}\n"
    if code != 0:
        return "abortada", log + "backup fallo; nada cambio\n"

    code, out = run_command(prop["update"], runner, root)
    log += f"[update] {out}\n"
    ok = code == 0
    if ok:
        code, out = run_command(_version_cmd(prop), runner, root)
        log += f"[verify version] {out}\n"
        ok = code == 0 and _version_matches(out, item["id"], expected)
    if ok and kind in ("pip", "uv-tool"):
        ci = next((v for v in prop["verify"] if v.startswith(CI_PREFIX)), CI_PREFIX)
        code, out = run_command(
            ci + ("" if " --fast" in ci else " --fast"), runner, root
        )
        log += f"[verify ci] {out}\n"
        ok = code == 0
    if ok:
        if kind == "claude-plugin":
            log += "requiere sesion nueva de Claude Code\n"
        return "aplicada", log

    rollback = prop["rollback"]
    if rollback.startswith(PROSE_PREFIXES):
        return "revertida-manual", log + f"rollback manual: {rollback}\n"
    if prev_version and manifest_cur and prev_version != manifest_cur:
        for prefix in ("==", "@v", "@"):
            rollback = rollback.replace(
                f"{prefix}{manifest_cur}", f"{prefix}{prev_version}"
            )
    code, out = run_command(rollback, runner, root)
    log += f"[rollback] {out}\n"
    if code != 0:
        return "revertida-manual", log + f"rollback fallo, hacer a mano: {rollback}\n"
    code, rb_out = run_command(_version_cmd(prop), runner, root)
    log += f"[verify rollback] {rb_out}\n"
    if code != 0 or (
        prev_version and not _version_matches(rb_out, item["id"], prev_version)
    ):
        return (
            "revertida-manual",
            log + f"rollback no verifico version previa ({prev_version})\n",
        )
    return "revertida", log


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.upstream_apply",
        description="Apply ONE upstream proposal (dry-run unless --approve).",
    )
    parser.add_argument("id")
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--accept-flags", action="store_true")
    parser.add_argument("--dir", type=Path, default=None)
    return parser


def main(
    argv: list[str] | None = None,
    *,
    runner: Runner = default_runner,
    root: Path = ROOT,
    out_dir: Path | None = None,
) -> int:
    args = _build_parser().parse_args(argv)
    out = out_dir or args.dir or OUT_DIR
    reports = sorted(out.glob("[0-9]*.json"))
    if not reports:
        print(f"sin JSON de propuestas en {out}")
        return 2
    report = json.loads(reports[-1].read_text(encoding="utf-8"))
    item = next((i for i in report["items"] if i["id"] == args.id), None)
    if item is None:
        print(f"id {args.id} no esta en {reports[-1].name}")
        return 2

    refusal = _refusal(item, args.accept_flags, reports[-1].stem)
    if refusal:
        print(f"RECHAZADO {args.id}: {refusal}")
        return 1
    if not args.approve:
        _print_plan(item, "DRY-RUN (sin --approve no se ejecuta nada)")
        return 0

    _print_plan(item, "APLICANDO")
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result, log = _apply(item, runner, root)
    log = redact_secrets(log)
    finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
    record = {
        "id": item["id"],
        "from": item.get("current"),
        "to": item.get("latest"),
        "result": result,
        "started": started,
        "finished": finished,
        "output": log[-OUTPUT_LIMIT:],
    }
    with (out / REGISTRY).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(log)
    print(f"RESULTADO {item['id']}: {result}")
    return 0 if result == "aplicada" else 1


if __name__ == "__main__":
    raise SystemExit(main())
