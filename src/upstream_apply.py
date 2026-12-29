"""Apply ONE upstream update proposal after explicit approval (spec 015, D046 escalon 3).

Reads the latest ``docs/healthchecks/upstreams/<date>.json`` written by
``upstream_prepare`` and runs the proposal of a single item:
pre-state, backup, official update command, verification and, if anything
fails, rollback. Without ``--approve`` it only prints the plan. Commands run
through ``subprocess`` without a shell; the runner is injectable for tests.

Escalon 4 (D046, D110): ``--auto-low-risk`` applies, without the operator,
only proposals classified low risk by :func:`classify_low_risk` (patch bump,
verdict ``lista`` with no flags, allowlisted commands, no bypass, never
``--accept-flags``). Each applied item is verified, checked with
``python -m src.local_ci --fast`` and reviewed by an advisor gate from a
provider other than the author (fail closed); any failure rolls back.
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
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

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
SAFE_PIN_RE = re.compile(r"^[A-Za-z0-9._:/@=+-]{1,128}(?: \(sha=[0-9a-f]{7,40}\))?$")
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


_PLUGIN_RE = re.compile(r"(?:\S+\s+)?([\w.-]+)@[\w.-]+")


def _plugin_versions(out: str, item_id: str) -> list[str] | None:
    """Versions of the plugin named exactly *item_id* in ``claude plugin list``.

    The version is on the line after ``name@marketplace``. ``None`` means the
    output is not such a listing.
    """
    found = None
    name = None
    for raw in out.splitlines():
        line = raw.strip()
        if line.startswith("Version:") and name is not None:
            found = found or []
            if name in _item_tokens(item_id):
                found.append(line.removeprefix("Version:").strip())
        plugin = _PLUGIN_RE.fullmatch(line)
        name = plugin.group(1).lower() if plugin else None
    return found


def _extract_item_version(out: str, item_id: str) -> str:
    """Extract version for item_id from command output (avoid grabbing another plugin's version)."""
    plugins = _plugin_versions(out, item_id)
    if plugins is not None:
        parsed = parse_version(plugins[0]) if len(plugins) == 1 else None
        return fmt_version(parsed) if parsed else ""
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


_VERSION_TOKEN_RE = re.compile(r"(?<![0-9A-Za-z.])v?(\d+(?:\.\d+)+[0-9A-Za-z.+-]*)")


def _full_version_tokens(text: str) -> list[str]:
    """Full version tokens in text, keeping any suffix (e.g. ``1.0.1rc1``)."""
    return [m.group(1).rstrip(".-+") for m in _VERSION_TOKEN_RE.finditer(text)]


def _version_matches(out: str, item_id: str, expected: str) -> bool:
    """Exact full-token version match; on multi-line listings match item_id too.

    The full token extracted from the output must equal ``expected`` exactly,
    so ``1.0.1`` never matches inside ``1.0.1rc1`` or ``1.0.10``.
    """
    if not expected:
        return False
    expected = str(expected).strip()
    plugins = _plugin_versions(out, item_id)
    if plugins is not None:
        return len(plugins) == 1 and expected in _full_version_tokens(plugins[0])
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if len(lines) <= 1:
        return expected in _full_version_tokens(out)
    tokens = _item_tokens(item_id)
    for ln in lines:
        low = ln.lower()
        if any(tok in low for tok in tokens) and expected in _full_version_tokens(ln):
            return True
    return False


def _version_matches_strict(out: str, item_id: str, expected: str) -> bool:
    """Strict auto-mode match: stable MAJOR.MINOR.PATCH, exact full token."""
    if not expected or not STABLE_VERSION_RE.fullmatch(str(expected).strip()):
        return False
    return _version_matches(out, item_id, str(expected).strip())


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
    prev_version = _extract_item_version(pre_out, item["id"])
    if not prev_version:
        return "abortada", log + "skipped: installed version unknown\n"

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


def _command_exes(command: str) -> list[str]:
    """First executable token of each ``&&`` step (pip-edit aware)."""
    edit = PIP_EDIT_RE.match(command)
    if edit:
        command = edit.group(3)
    exes: list[str] = []
    for step in command.split(" && "):
        step = step.rsplit(" > ", 1)[0].strip().split("  #")[0].strip()
        if not step:
            continue
        try:
            argv = shlex.split(step)
        except ValueError:
            exes.append("")
            continue
        if argv:
            exes.append(argv[0])
    return exes


STABLE_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def _is_patch_bump(current_raw: str, latest_raw: str) -> bool:
    cur_raw, lat_raw = str(current_raw or "").strip(), str(latest_raw or "").strip()
    if not STABLE_VERSION_RE.fullmatch(cur_raw) or not STABLE_VERSION_RE.fullmatch(
        lat_raw
    ):
        return False
    cur = tuple(int(n) for n in cur_raw.split("."))
    lat = tuple(int(n) for n in lat_raw.split("."))
    return cur[:2] == lat[:2] and lat[2] > cur[2]


def classify_low_risk(item: dict, report_date: str) -> tuple[bool, str]:
    """Conservative low-risk classifier for ``--auto-low-risk``.

    Low risk only when every condition holds: verdict ``lista`` (so no
    ``--accept-flags`` is ever needed), no risk flags from upstream_prepare,
    an executable mechanism, a patch-only bump, no bypass, every command
    executable allowlisted by :func:`_is_allowed_exe`, and the proposal is
    byte-identical to the one upstream_prepare generates. Everything else
    is not low risk and is only reported.
    """
    verdict = item.get("verdict")
    if verdict == "revisar":
        return (
            False,
            "verdict revisar: requires --accept-flags, never used in auto mode",
        )
    if verdict != "lista":
        return False, f"verdict {verdict}: not lista"
    flags = item.get("flags") or []
    if flags:
        names = [
            f.get("flag", str(f)) if isinstance(f, dict) else str(f) for f in flags
        ]
        return False, f"risk flags present (new permissions/flags): {', '.join(names)}"
    prop = item.get("proposal")
    if not prop:
        return False, "sin propuesta en el JSON"
    mechanism = prop.get("mechanism") or item.get("mechanism")
    if mechanism in ("app", "manual"):
        return False, f"mechanism {mechanism}: operator step, not automatable"
    if not _is_patch_bump(
        str(item.get("current") or ""), str(item.get("latest") or "")
    ):
        return (
            False,
            f"not a patch bump: {item.get('current')} -> {item.get('latest')}",
        )
    rollback = str(prop.get("rollback") or "")
    if not rollback.strip() or rollback.startswith(PROSE_PREFIXES):
        return False, "not-low-risk: no executable rollback"
    if not _command_exes(rollback):
        return False, "not-low-risk: no executable rollback"
    try:
        version_cmd = _version_cmd(prop)
    except (KeyError, IndexError, TypeError):
        return False, "not-low-risk: no executable rollback"
    if not version_cmd:
        return False, "not-low-risk: no executable rollback"
    for command in _commands(prop):
        if has_bypass(command):
            return False, f"bypass/--force in command: {command}"
    checked = [prop["update"], prop["backup"], version_cmd, rollback]
    for command in checked:
        for exe in _command_exes(command):
            token = _python() if exe == "$FRANKENBRAIN_PYTHON" else exe
            if not _is_allowed_exe(token):
                return False, f"executable not allowlisted: {exe}"
    refusal = _refusal(item, False, report_date)
    if refusal:
        return False, refusal
    return True, "low-risk patch bump, verdict lista, no flags, allowlisted, no bypass"


def is_low_risk(item: dict, report_date: str) -> bool:
    return classify_low_risk(item, report_date)[0]


def _do_rollback(
    item: dict,
    runner: Runner,
    root: Path,
    prev_version: str,
    manifest_cur: str,
    log: str,
) -> tuple[bool, str]:
    """Run the proposal rollback and verify the previous version; returns (ok, log)."""
    rollback = item["proposal"]["rollback"]
    if rollback.startswith(PROSE_PREFIXES):
        return False, log + f"rollback manual requerido: {rollback}\n"
    if prev_version and manifest_cur and prev_version != manifest_cur:
        for prefix in ("==", "@v", "@"):
            rollback = rollback.replace(
                f"{prefix}{manifest_cur}", f"{prefix}{prev_version}"
            )
    code, out = run_command(rollback, runner, root)
    log += f"[rollback] {out}\n"
    if code != 0:
        return False, log + f"rollback fallo, hacer a mano: {rollback}\n"
    code, rb_out = run_command(_version_cmd(item["proposal"]), runner, root)
    log += f"[verify rollback] {rb_out}\n"
    if code != 0 or (
        prev_version and not _version_matches_strict(rb_out, item["id"], prev_version)
    ):
        return False, log + f"rollback no verifico version previa ({prev_version})\n"
    return True, log


def _select_advisor_provider(
    author: str | None, routes: dict, quota: dict
) -> str | None:
    """First quota-ordered provider in routes, excluding the author."""
    statuses = {row["agent"]: row["status"] for row in quota.get("agents", [])}
    for name in quota.get("recommended_order", []):
        if author and name == author:
            continue
        if name in routes and statuses.get(name) in ("AVAILABLE", "NO_DATA"):
            return name
    return None


def _plan_text(item: dict) -> str:
    prop = item.get("proposal") or {}
    try:
        version_cmd = _version_cmd(prop)
    except Exception:
        version_cmd = ""
    verify = " | ".join(str(v) for v in prop.get("verify") or [])
    return "\n".join(
        [
            f"item: {item.get('id')} {item.get('current')} -> {item.get('latest')}",
            f"pre-state: {version_cmd}",
            f"backup: {prop.get('backup', '')}",
            f"update: {prop.get('update', '')}",
            f"verify: {verify}",
            f"rollback: {prop.get('rollback', '')}",
        ]
    )


def _ci_summary_lines(ci_out: str) -> list[str]:
    """Summary lines of a ``local_ci --fast`` run (lines with a PASS count)."""
    lines = [ln.strip() for ln in str(ci_out or "").splitlines() if ln.strip()]
    return [
        ln
        for ln in lines
        if re.search(r"\d+\s+PASS\b", ln) or ln.lower().startswith("summary:")
    ]


def _approve_evidence_ok(evidence: Any, target: str, ci_out: str = "") -> bool:
    """APPROVE evidence must quote the verified target version and CI summary."""
    if not isinstance(evidence, str) or len(evidence.strip()) < 20:
        return False
    if target and str(target) not in evidence:
        return False
    summaries = _ci_summary_lines(ci_out)
    if summaries:
        quotes = set(summaries)
        for ln in summaries:
            match = re.search(r"\d+\s+PASS\b", ln)
            if match:
                quotes.add(match.group(0))
        return any(q in evidence for q in quotes)
    return bool(re.search(r"\d+\s+PASS\b", evidence))


def _advisor_gate(
    item: dict,
    root: Path,
    state_dir: Path,
    *,
    spawn: Callable[..., Any] | None = None,
    dispatch_fn: Callable[..., Any] | None = None,
    author: str | None = None,
    plan: str | None = None,
    pre_out: str | None = None,
    post_out: str | None = None,
    ci_out: str | None = None,
    **context: Any,
) -> dict[str, Any]:
    """Advisor gate from a provider other than the author.

    Dispatches through ``src.delegate_dispatch.dispatch(run=spawn)`` and
    requires a JSON verdict with evidence. Fail closed: any missing route,
    dispatch failure or non-APPROVE answer returns a non-APPROVE verdict.
    """
    from src import delegate_dispatch
    from src.delegate_budget import Budget
    from src.delegate_fallback import FallbackPolicy

    provider, route = "claude", None
    try:
        from src import council, quota_status

        routes = council.load_routes()
        quota = quota_status.build_report()
        picked = _select_advisor_provider(author, routes, quota)
        if picked is None:
            return {"verdict": "BLOCKED", "reason": "no advisor route available"}
        provider, route = picked, routes.get(picked, "claude:advisor")
    except Exception as exc:  # setup must fail closed, not crash the gate
        if dispatch_fn is None:
            return {"verdict": "BLOCKED", "reason": f"advisor setup: {exc}"}
        provider = next(
            (n for n in ("claude", "codex", "agy", "muse") if n != author),
            "claude",
        )
        route = f"{provider}:advisor"
    plan_text = plan or context.get("plan_text") or _plan_text(item)
    pre_text = (
        pre_out
        if pre_out is not None
        else context.get("pre_version_output", context.get("pre_state", ""))
    )
    post_text = (
        post_out
        if post_out is not None
        else context.get("post_version_output", context.get("verify_output", ""))
    )
    ci_text = (
        ci_out
        if ci_out is not None
        else context.get("ci_output", context.get("ci_summary", ""))
    )
    ci_text = str(ci_text or "")
    ci_summaries = _ci_summary_lines(ci_text)
    ci_section = "\n".join(ci_summaries) if ci_summaries else ci_text.strip()
    task = delegate_dispatch.DelegationTask(
        task_id=f"upstream-auto-{item['id']}",
        prompt=(
            "Read-only advisor review. Do not edit files. An automated patch "
            f"update of {item['id']} from {item.get('current')} to "
            f"{item.get('latest')} was applied and verified. Judge whether "
            "keeping it is safe from the evidence below; do not assume CI "
            "passed without quoting it.\n\n"
            f"Plan:\n{plan_text}\n\n"
            f"Version check before (exact output):\n{str(pre_text or '')}\n\n"
            f"Version check after (exact output):\n{str(post_text or '')}\n\n"
            f"local_ci --fast summary:\n{ci_section}\n\n"
            f"local_ci --fast output (exact):\n{ci_text}\n\n"
            "Return JSON only: "
            '{"verdict":"APPROVE|CHANGES","findings":[],"evidence":"..."}. '
            "APPROVE requires evidence that quotes at least the verified "
            f"target version {item.get('latest')} AND the CI summary line "
            "(e.g. the '11 PASS' line above) verbatim."
        ),
        repo=str(root),
        cwd=str(root),
        agent=provider,
        route=route or "claude:advisor",
    )
    try:
        outcome = (dispatch_fn or delegate_dispatch.dispatch)(
            task,
            allowlist=[str(root)],
            run=spawn or delegate_dispatch.spawn,
            policy=FallbackPolicy(max_attempts=1),
            budget=Budget(200000),
            log_path=state_dir / "upstream-auto-delegate.jsonl",
            timeout_s=600,
        )
    except Exception as exc:  # advisor must fail closed, never open
        return {"verdict": "BLOCKED", "reason": f"advisor dispatch: {exc}"}
    if getattr(outcome, "status", None) != "ok" or not getattr(outcome, "output", None):
        return {"verdict": "BLOCKED", "reason": getattr(outcome, "reason", "no output")}
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", outcome.output):
        try:
            answer, _ = decoder.raw_decode(outcome.output[match.start() :])
        except ValueError:
            continue
        if not isinstance(answer, dict):
            break
        evidence = answer.get("evidence")
        target = str(item.get("latest") or "")
        if (
            answer.get("verdict") not in ("APPROVE", "CHANGES")
            or not isinstance(answer.get("findings"), list)
            or not all(isinstance(x, str) for x in answer["findings"])
            or not isinstance(evidence, str)
        ):
            break
        if answer.get("verdict") == "CHANGES":
            return {
                "verdict": "CHANGES",
                "findings": answer["findings"],
                "evidence": evidence,
                "provider": provider,
            }
        if _approve_evidence_ok(evidence, target, ci_text):
            return {
                "verdict": "APPROVE",
                "findings": answer["findings"],
                "evidence": evidence,
                "provider": provider,
            }
        break
    return {"verdict": "BLOCKED", "reason": "invalid or empty advisor answer"}


def _auto_apply_one(
    item: dict,
    runner: Runner,
    root: Path,
    state_dir: Path,
    *,
    spawn: Callable[..., Any] | None = None,
    dispatch_fn: Callable[..., Any] | None = None,
    advisor_fn: Callable[[dict], Any] | None = None,
    author: str | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """Backup, apply, verify, CI and advisor gate for one low-risk item.

    Returns ``(status, log, advisor)`` with status ``applied``,
    ``rolled-back`` (verified), ``rollback-failed`` (unverified) or
    ``skipped``. Any failure after the backup triggers the rollback.
    """
    prop = item["proposal"]
    log = ""
    expected = item.get("latest") or ""
    parsed = parse_version(str(expected))
    if parsed:
        expected = fmt_version(parsed)
    manifest_cur = item.get("current") or ""
    parsed_cur = parse_version(str(manifest_cur))
    if parsed_cur:
        manifest_cur = fmt_version(parsed_cur)

    def rolled_back(
        reason: str, prev: str, advisor: dict[str, Any]
    ) -> tuple[str, str, dict]:
        ok, rb_log = _do_rollback(item, runner, root, prev, manifest_cur, log)
        if ok:
            return "rolled-back", rb_log + f"{reason}; rollback verificado\n", advisor
        return (
            "rollback-failed",
            rb_log + f"{reason}; rollback no verificado (ver log)\n",
            advisor,
        )

    code, pre_out = run_command(_version_cmd(prop), runner, root)
    log += f"[pre-state] {pre_out}\n"
    if code != 0:
        return "rolled-back", log + "pre-state fallo; nada aplicado\n", {}
    prev_version = _extract_item_version(pre_out, item["id"])
    if not prev_version:
        return "skipped", log + "skipped: installed version unknown\n", {}
    if prev_version != manifest_cur:
        return (
            "skipped",
            log + f"installed version {prev_version} != proposal from "
            f"{manifest_cur}; skipped\n",
            {},
        )
    code, out = run_command(prop["backup"], runner, root)
    log += f"[backup] {out}\n"
    if code != 0:
        return "rolled-back", log + "backup fallo; nada cambio\n", {}
    code, out = run_command(prop["update"], runner, root)
    log += f"[update] {out}\n"
    if code != 0:
        return rolled_back("update fallo", prev_version, {})
    code, post_out = run_command(_version_cmd(prop), runner, root)
    log += f"[verify version] {post_out}\n"
    if code != 0 or not _version_matches_strict(post_out, item["id"], expected):
        return rolled_back("verify version fallo", prev_version, {})
    code, ci_out = run_command("python -m src.local_ci --fast", runner, root)
    log += f"[verify ci] {ci_out}\n"
    if code != 0:
        return rolled_back("local_ci --fast fallo", prev_version, {})
    if advisor_fn is not None:
        try:
            raw = advisor_fn(item)
        except Exception as exc:  # fail closed
            raw = {"verdict": "BLOCKED", "reason": f"advisor: {exc}"}
        advisor: dict[str, Any] = (
            raw
            if isinstance(raw, dict)
            else (
                {"verdict": str(raw)}
                if raw
                else {"verdict": "BLOCKED", "reason": "no answer"}
            )
        )
        if advisor.get("verdict") == "APPROVE" and not _approve_evidence_ok(
            advisor.get("evidence"), expected, ci_out
        ):
            advisor = {
                **advisor,
                "verdict": "BLOCKED",
                "reason": "advisor APPROVE sin evidence con version y CI",
            }
    else:
        advisor = _advisor_gate(
            item,
            root,
            state_dir,
            spawn=spawn,
            dispatch_fn=dispatch_fn,
            author=author,
            plan=_plan_text(item),
            pre_out=pre_out,
            post_out=post_out,
            ci_out=ci_out,
        )
    log += f"[advisor] {json.dumps(advisor, ensure_ascii=False)}\n"
    if advisor.get("verdict") != "APPROVE":
        return rolled_back(
            f"advisor no aprobo ({advisor.get('verdict')})", prev_version, advisor
        )
    return "applied", log, advisor


def _write_auto_report(
    state_dir: Path, day: str, results: list[dict], dry_run: bool
) -> None:
    reports = state_dir / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Upstream auto-low-risk {day}",
        "",
        f"Modo: {'dry-run' if dry_run else 'auto'}",
        "",
        "| pieza | de | a | resultado | motivo |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        reason = str(r.get("reason") or "").replace("|", "/")
        lines.append(
            f"| {r['id']} | {r.get('from') or '-'} | {r.get('to') or '-'} "
            f"| {r['status']} | {reason} |"
        )
    lines += ["", "## Detalle", ""]
    for r in results:
        lines += [
            f"### {r['id']}: {r['status']}",
            "",
            "```",
            str(r.get("output") or "")[-OUTPUT_LIMIT:],
            "```",
            "",
        ]
    (reports / f"upstream-auto-{day}.md").write_text("\n".join(lines), encoding="utf-8")
    record = {
        "date": day,
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dry_run": dry_run,
        "results": [
            {k: v for k, v in r.items() if k != "output"}
            | {"output": str(r.get("output") or "")[-OUTPUT_LIMIT:]}
            for r in results
        ],
    }
    with (state_dir / "upstream-auto.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_auto_low_risk(
    *,
    runner: Runner = default_runner,
    root: Path = ROOT,
    out_dir: Path | None = None,
    state_dir: Path | None = None,
    dry_run: bool = False,
    spawn: Callable[..., Any] | None = None,
    dispatch_fn: Callable[..., Any] | None = None,
    advisor_fn: Callable[[dict], Any] | None = None,
    author: str | None = None,
) -> int:
    """Apply only low-risk proposals from the latest prepare report."""
    if not author:
        print("RECHAZADO auto: --author <provider> es requerido con --auto-low-risk")
        return 2
    out = out_dir or OUT_DIR
    reports = sorted(out.glob("[0-9]*.json"))
    if not reports:
        print(f"sin JSON de propuestas en {out}")
        return 2
    report = json.loads(reports[-1].read_text(encoding="utf-8"))
    report_date = reports[-1].stem
    if state_dir is None:
        from src.learning_capture import state_dir as _default_state_dir

        state_dir = _default_state_dir()
    results: list[dict] = []
    for item in report.get("items", []):
        low, reason = classify_low_risk(item, report_date)
        base = {
            "id": item.get("id"),
            "from": item.get("current"),
            "to": item.get("latest"),
        }
        if dry_run:
            status = "would-apply" if low else "reported"
            print(f"{'WOULD-APPLY' if low else 'REPORTED'} {item.get('id')}: {reason}")
            results.append({**base, "status": status, "reason": reason, "output": ""})
            continue
        if not low:
            print(f"REPORTED {item.get('id')}: {reason}")
            results.append(
                {**base, "status": "reported", "reason": reason, "output": ""}
            )
            continue
        status, log, advisor = _auto_apply_one(
            item,
            runner,
            root,
            state_dir,
            spawn=spawn,
            dispatch_fn=dispatch_fn,
            advisor_fn=advisor_fn,
            author=author,
        )
        log = redact_secrets(log)
        print(log)
        print(f"RESULTADO {item.get('id')}: {status}")
        results.append(
            {
                **base,
                "status": status,
                "reason": reason,
                "advisor": advisor.get("verdict"),
                "provider": advisor.get("provider"),
                "output": log,
            }
        )
        if status == "rollback-failed":
            print(
                f"ROLLBACK-FAILED {item.get('id')}: rollback no verificado; "
                "SE DETIENE EL LOTE"
            )
            break
    if not dry_run:
        _write_auto_report(state_dir, date.today().isoformat(), results, dry_run=False)
    return (
        1
        if any(r["status"] in ("rolled-back", "rollback-failed") for r in results)
        else 0
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.upstream_apply",
        description="Apply ONE upstream proposal (dry-run unless --approve).",
    )
    parser.add_argument("id", nargs="?", default=None)
    parser.add_argument("--approve", action="store_true")
    parser.add_argument("--accept-flags", action="store_true")
    parser.add_argument("--dir", type=Path, default=None)
    parser.add_argument("--auto-low-risk", action="store_true")
    parser.add_argument("--author", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--state-dir", type=Path, default=None)
    return parser


def main(
    argv: list[str] | None = None,
    *,
    runner: Runner = default_runner,
    root: Path = ROOT,
    out_dir: Path | None = None,
    state_dir: Path | None = None,
    spawn: Callable[..., Any] | None = None,
    dispatch_fn: Callable[..., Any] | None = None,
    advisor_fn: Callable[[dict], Any] | None = None,
    dispatch: Callable[..., Any] | None = None,
) -> int:
    args = _build_parser().parse_args(argv)
    if args.auto_low_risk:
        if args.accept_flags:
            print("RECHAZADO auto: --accept-flags nunca se usa en modo auto")
            return 1
        if not args.author:
            print(
                "RECHAZADO auto: --author <provider> es requerido "
                "con --auto-low-risk"
            )
            return 2
        return run_auto_low_risk(
            runner=runner,
            root=root,
            out_dir=out_dir or args.dir or OUT_DIR,
            state_dir=state_dir or args.state_dir,
            dry_run=args.dry_run,
            spawn=spawn,
            dispatch_fn=dispatch_fn or dispatch,
            advisor_fn=advisor_fn,
            author=args.author,
        )
    if not args.id:
        _build_parser().error("id requerido salvo con --auto-low-risk")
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
