"""Deterministic skeleton for the unattended FBK lane (D111 step 1)."""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable

from src import council, diff_guard, file_lock, quota_status
from src import delegate_dispatch
from src.child_env import build_child_env
from src.delegate_budget import Budget
from src.delegate_fallback import FallbackPolicy
from src.learning_capture import state_dir as default_state_dir

Runner = Callable[[list[str], Path], tuple[int, str]]
STEP_RE = re.compile(r"^## .+ - (OK|FALLO \(exit (\d+)\)), \d+s\s*$", re.MULTILINE)
MAX_ATTEMPTS = 3
LANE_DEADLINE_S = 3600
DISPATCH_TIMEOUT_S = 1200
ADVISOR_TIMEOUT_S = 600
MAX_STAGED_FILES = 40
MAX_ADDED_BYTES = 400 * 1024
MAX_REPORT_AGE_DAYS = 8
ROUTE = "codex:gpt-6-sol:high"
CHILD_ALLOW = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "TEMP",
    "TMP",
    "APPDATA",
    "LOCALAPPDATA",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "COMSPEC",
    *(() if os.name == "nt" else ("HOME", "TMPDIR", "LANG")),
)
CHILD_REQUIRED = ("PATH", "SYSTEMROOT" if os.name == "nt" else "HOME")


def run_command(
    argv: list[str],
    cwd: Path,
    *,
    timeout_s: float | None = None,
    trusted_repo: Path | None = None,
) -> tuple[int, str]:
    with tempfile.TemporaryDirectory(prefix="fbk-lane-pycache-") as cache:
        env = None
        if trusted_repo is not None:
            # F1 (advisor r3): gates run delegate-authored tests, so they get
            # the same scrubbed environment as the delegate, never os.environ.
            env = {
                **build_child_env(CHILD_ALLOW, dict(os.environ), CHILD_REQUIRED),
                "PYTHONPATH": str(trusted_repo),
                "PYTHONSAFEPATH": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONPYCACHEPREFIX": cache,
            }
        result = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_s
            or (DISPATCH_TIMEOUT_S if "src.worker_verify" in argv else 60),
            env=env,
        )
    return result.returncode, result.stdout


def current_quota() -> dict[str, object]:
    report = quota_status.build_report()
    width = quota_status.compute_width(
        os.cpu_count(), quota_status.available_memory_bytes(), report["agents"]
    )
    codex = next((a for a in report["agents"] if a["agent"] == "codex"), None)
    return {
        "width": width["width"],
        "codex_status": codex["status"] if codex else "BLOCKED",
    }


@dataclass(frozen=True)
class Worktree:
    path: Path
    branch: str
    base_sha: str
    repo: Path


def create_worktree(
    repo: Path, mode: str, day: str, run_id: str, runner: Runner = run_command
) -> Worktree:
    code, base_sha = runner(["git", "rev-parse", "master"], repo)
    if code != 0 or not base_sha.strip():
        raise RuntimeError("No se pudo leer el SHA de master")
    path = repo / ".frankenbrain" / "lane" / run_id
    branch = f"lane/{mode}-{day}-{run_id}"
    code, _ = runner(
        ["git", "worktree", "add", str(path), "-b", branch, "master"], repo
    )
    if code != 0:
        raise RuntimeError("git worktree add falló")
    return Worktree(path, branch, base_sha.strip(), repo)


def remove_worktree(
    worktree: Worktree, runner: Runner = run_command, *, merged: bool = False
) -> None:
    code, _ = runner(["git", "worktree", "remove", str(worktree.path)], worktree.repo)
    if code != 0:
        raise RuntimeError("git worktree remove falló; el worktree se conserva")
    if merged:
        code, _ = runner(["git", "branch", "-d", worktree.branch], worktree.repo)
        if code != 0:
            raise RuntimeError("git branch -d falló; la rama se conserva")


def write_report(
    state: Path,
    mode: str,
    day: str,
    run_id: str,
    decision: str,
    reason: str,
    steps: list[tuple[str, int | None]],
    details: list[dict[str, object]] | None = None,
) -> None:
    reports = state / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    record = {
        "mode": mode,
        "date": day,
        "run_id": run_id,
        "decision": decision,
        "reason": reason,
        "steps": [{"name": name, "exit_code": code} for name, code in steps],
        "details": details or [],
    }
    lines = [
        f"# Carril {mode} — {day}",
        "",
        "## Pasos",
        *[
            f"- {name}: exit {code if code is not None else 'no ejecutado'}"
            for name, code in steps
        ],
        "",
        f"Decisión: {decision}",
        f"Motivo: {reason}",
        "",
        "## Evidencia",
        *[f"- {json.dumps(item, ensure_ascii=False)}" for item in details or []],
        "",
    ]
    (reports / f"lane-{mode}-{day}-{run_id}.md").write_text(
        "\n".join(lines), encoding="utf-8"
    )
    with (state / "lane.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def weekly_result(state: Path) -> tuple[str, str]:
    reports = sorted(
        (state / "reports").glob("weekly-health-????-??-??.md"), reverse=True
    )
    if not reports:
        return "aborted-no-report", "No existe informe semanal"
    try:
        report_day = date.fromisoformat(reports[0].stem.removeprefix("weekly-health-"))
    except ValueError:
        return "aborted-invalid-report", "Fecha del informe semanal inválida"
    if not 0 <= (date.today() - report_day).days <= MAX_REPORT_AGE_DAYS:
        return "noop-stale-report", "Informe semanal fuera del plazo de ocho días"
    content = reports[0].read_text(encoding="utf-8-sig")
    matches = STEP_RE.findall(content)
    if not matches:
        return "aborted-invalid-report", "Informe semanal sin pasos reconocibles"
    if any(mark != "OK" for mark, _ in matches):
        return "repair", f"Fallaron pasos en {reports[0].name}"
    if "Todos los pasos terminaron con exit 0." not in content:
        return "aborted-invalid-report", "Resumen semanal inconsistente"
    return "noop", "Todos los pasos semanales terminaron con exit 0"


def advisor_gate(
    worktree: Worktree,
    commit: str,
    brief: str,
    state: Path,
    run_id: str,
    round_number: int,
    spawn: Callable[..., object],
    timeout_s: float = ADVISOR_TIMEOUT_S,
) -> dict[str, object]:
    """Ask an available independent provider for an evidence-backed review."""
    try:
        routes = council.load_routes()
        quota = quota_status.build_report()
    except (OSError, ValueError, KeyError) as exc:
        return {"verdict": "BLOCKED", "reason": f"advisor setup: {exc}"}
    statuses = {row["agent"]: row["status"] for row in quota["agents"]}
    provider = next(
        (
            name
            for name in quota["recommended_order"]
            if name != "codex"
            and name in routes
            and statuses.get(name) in ("AVAILABLE", "NO_DATA")
        ),
        None,
    )
    if provider is None:
        return {"verdict": "BLOCKED", "reason": "no advisor route available"}
    task = delegate_dispatch.DelegationTask(
        task_id=f"lane-{run_id}-advisor-{round_number}",
        prompt=(
            "Read-only advisor review. Do not edit files. Review the acceptance "
            "criteria and commit diff independently in this worktree. "
            f"Commit: {commit}. Run git show --stat and git diff {worktree.base_sha}..{commit}.\n\n"
            f"Brief:\n{brief}\n\nReturn JSON only: "
            '{"verdict":"APPROVE|CHANGES","findings":[],"evidence":"..."}. '
            "APPROVE requires concrete evidence."
        ),
        repo=str(worktree.path),
        cwd=str(worktree.path),
        agent=provider,
        route=routes[provider],
    )
    try:
        outcome = delegate_dispatch.dispatch(
            task,
            allowlist=[str(worktree.repo)],
            run=spawn,
            policy=FallbackPolicy(max_attempts=1),
            budget=Budget(200000),
            log_path=state / "lane-delegate.jsonl",
            timeout_s=timeout_s,
        )
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return {"verdict": "BLOCKED", "reason": f"advisor dispatch: {exc}"}
    if outcome.status != "ok" or not outcome.output:
        return {"verdict": "BLOCKED", "reason": outcome.reason}
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", outcome.output):
        try:
            answer, _ = decoder.raw_decode(outcome.output[match.start() :])
        except ValueError:
            continue
        if not isinstance(answer, dict):
            break
        if (
            answer.get("verdict") in ("APPROVE", "CHANGES")
            and isinstance(answer.get("findings"), list)
            and all(isinstance(item, str) for item in answer["findings"])
            and isinstance(answer.get("evidence"), str)
            and answer["evidence"].strip()
        ):
            return {
                "verdict": answer["verdict"],
                "findings": answer["findings"],
                "evidence": answer["evidence"],
                "provider": provider,
            }
        break
    return {"verdict": "BLOCKED", "reason": "invalid or empty advisor answer"}


def write_brief(state: Path, run_id: str) -> Path:
    reports = sorted(
        (state / "reports").glob("weekly-health-????-??-??.md"), reverse=True
    )
    content = reports[0].read_text(encoding="utf-8-sig")
    lines = content.splitlines()
    failed = []
    for index, line in enumerate(lines):
        if STEP_RE.match(line) and "FALLO" in line:
            failed.append("\n".join(lines[index : index + 12])[:2000])
    brief = state / f"lane-brief-{run_id}.md"
    brief.write_text(
        "# Reparar weekly-health\n\n"
        + "\n\n".join(failed)
        + "\n\nCriterio medible: todos los pasos fallidos salen con exit 0."
        + f"\nMáximo {MAX_ATTEMPTS} intentos. Cierra con handoff note: done, files, "
        "commands with real output, not verified, discarded hypotheses, pending."
        "\nDo not commit or push.\n",
        encoding="utf-8",
    )
    return brief


def protected_path(path: str) -> bool:
    normalized = path.replace("\\", "/").lower()
    parts = normalized.split("/")
    name = parts[-1]
    if parts[0] not in {"src", "tests", "docs", "specs"}:
        return True
    return (
        name
        in {
            "conftest.py",
            "pytest.ini",
            "pyproject.toml",
            "setup.cfg",
            "tox.ini",
            ".coveragerc",
            "sitecustomize.py",
            "usercustomize.py",
        }
        or name.endswith(".pth")
        or normalized.startswith("src/")
        and (
            name
            in {
                "lane_runner.py",
                "local_ci.py",
                "worker_verify.py",
                "council.py",
                "secrets_gate.py",
                "diff_guard.py",
                "security_check.py",
                "privacy_guard.py",
                "measurable_gate.py",
                "child_env.py",
                "quota_status.py",
                "file_lock.py",
                "frontmatter.py",
                "workspace.py",
                "_vault.py",
                "vault_lock.py",
                "learning_capture.py",
                "harness_sync.py",
                "harness_sync_auto.py",
                "linux_units.py",
                "public_export.py",
            }
            or name.startswith(("delegate_", "hardstop"))
        )
    )


def has_added_bypass_marker(diff_text: str) -> bool:
    return any(
        line.startswith("+")
        and not line.startswith("+++")
        and "secrets-gate: allow" in line.lower()
        for line in diff_text.splitlines()
    )


def denied_path(path: str) -> bool:
    parts = path.replace("\\", "/").lower().split("/")
    return any(
        part.startswith((".env", ".git"))
        or part == ".frankenbrain"
        or part.endswith((".key", ".pem"))
        for part in parts
    )


def repair_lane(
    state: Path,
    repo: Path,
    day: str,
    run_id: str,
    runner: Runner,
    steps: list[tuple[str, int | None]],
    details: list[dict[str, object]],
    deadline: float,
    clock: Callable[[], float],
) -> tuple[str, str]:
    def command(argv: list[str], cwd: Path) -> tuple[int, str]:
        remaining = deadline - clock()
        if remaining <= 0:
            raise TimeoutError("lane deadline")
        if runner is run_command:
            code, output = run_command(
                argv,
                cwd,
                timeout_s=min(
                    remaining, DISPATCH_TIMEOUT_S if "src.worker_verify" in argv else 60
                ),
                trusted_repo=repo if "-m" in argv else None,
            )
        else:
            code, output = runner(argv, cwd)
        steps.append((" ".join(argv), code))
        details.append(
            {"argv": argv, "exit_code": code, "output_excerpt": output[:500]}
        )
        return code, output

    worktree = create_worktree(repo, "repair", day, run_id, command)
    details.append({"base_sha": worktree.base_sha, "branch": worktree.branch})
    decision, reason = "discarded", "Tres intentos sin verificación verde"
    keep_branch = False
    try:
        brief = write_brief(state, run_id)
        source = dict(os.environ)
        env = build_child_env(CHILD_ALLOW, source, CHILD_REQUIRED)
        env = {
            **env,
            "FBK_LANE_MODE": "unattended",
            "FBK_LANE_ROOT": str(worktree.path),
        }

        def lane_spawn(
            argv: list[str], **kwargs: object
        ) -> subprocess.CompletedProcess:
            return delegate_dispatch.spawn(argv, **{**kwargs, "env": env})

        advisor_round = 0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if clock() >= deadline:
                return "aborted-deadline", "Límite de 60 minutos agotado"
            task = delegate_dispatch.DelegationTask(
                task_id=f"lane-{run_id}-{attempt}",
                prompt=brief.read_text(encoding="utf-8"),
                repo=str(worktree.path),
                cwd=str(worktree.path),
                agent="codex",
                route=ROUTE,
            )
            argv = delegate_dispatch.build_command(task, worktree.path)
            details.append({"dispatch_argv": argv, "attempt": attempt})
            outcome = delegate_dispatch.dispatch(
                task,
                allowlist=[str(repo)],
                run=lane_spawn,
                policy=FallbackPolicy(max_attempts=1),
                budget=Budget(200000),
                log_path=state / "lane-delegate.jsonl",
                timeout_s=min(DISPATCH_TIMEOUT_S, max(0, deadline - clock())),
            )
            steps.append((f"dispatch {attempt}", 0 if outcome.status == "ok" else 1))
            details.append(
                {"dispatch_status": outcome.status, "reason": outcome.reason}
            )
            code, changed = command(
                ["git", "status", "--porcelain", "--untracked-files=all"], worktree.path
            )
            if code != 0:
                return "aborted-git-status", "No se pudo leer el worktree"
            if not changed.strip():
                return (
                    ("noop", "El delegado no produjo cambios")
                    if attempt == 1
                    else ("discarded", "Intento posterior sin cambios")
                )
            code, _ = command(["git", "add", "-A"], worktree.path)
            if code != 0:
                return "aborted-commit", "git add falló"
            code, names = command(
                ["git", "diff", "--no-renames", "--cached", "--name-only"],
                worktree.path,
            )
            if code != 0:
                return "aborted-guard", "No se pudo leer el índice"
            paths = names.splitlines()
            if any(protected_path(path) for path in paths):
                return "aborted-protected-path", "Ruta de control modificada"
            if len(paths) > MAX_STAGED_FILES or any(
                denied_path(path) for path in paths
            ):
                return "aborted-guard", "Ruta denegada o demasiados archivos"
            code, numstat = command(
                ["git", "diff", "--no-renames", "--cached", "--numstat"], worktree.path
            )
            if code != 0:
                return "aborted-guard", "No se pudo medir el índice"
            for line in numstat.splitlines():
                columns = line.split("\t", 2)
                if len(columns) != 3 or not columns[0].isdigit():
                    return "aborted-guard", "Tamaño de cambio no medible"
            code, blob_paths = command(
                [
                    "git",
                    "diff",
                    "--no-renames",
                    "--cached",
                    "--diff-filter=ACMR",
                    "--name-only",
                ],
                worktree.path,
            )
            if code != 0:
                return "aborted-guard", "No se pudo listar blobs staged"
            added_bytes = 0
            for path in blob_paths.splitlines():
                code, size = command(
                    ["git", "cat-file", "-s", f":{path}"], worktree.path
                )
                if code != 0 or not size.strip().isdigit():
                    return "aborted-guard", "Tamaño de blob no medible"
                added_bytes += int(size.strip())
            if added_bytes > MAX_ADDED_BYTES:
                return "aborted-guard", "Cambio demasiado grande"
            for module in ("src.secrets_gate", "src.diff_guard"):
                code, _ = command(
                    [
                        sys.executable,
                        "-m",
                        module,
                        "--staged",
                        "--root",
                        str(worktree.path),
                    ],
                    repo,
                )
                if code != 0:
                    return "aborted-guard", f"{module} rechazó el índice"
            summary = "weekly-health"
            code, _ = command(
                ["git", "commit", "-m", f"lane(repair): {summary} [run {run_id}]"],
                worktree.path,
            )
            if code != 0:
                return "aborted-commit", "git commit falló"
            code, sha = command(["git", "rev-parse", "HEAD"], worktree.path)
            if code != 0 or not sha.strip():
                return "aborted-commit", "No se pudo leer el SHA de rama"
            details.append({"branch_sha": sha.strip()})
            code, full_paths = command(
                [
                    "git",
                    "diff",
                    "--no-renames",
                    "--name-only",
                    f"{worktree.base_sha}..{sha.strip()}",
                ],
                worktree.path,
            )
            if code != 0:
                return "aborted-guard", "No se pudo listar el diff completo"
            if any(protected_path(path) for path in full_paths.splitlines()):
                return "aborted-protected-path", "Ruta de control en el diff completo"
            if any(denied_path(path) for path in full_paths.splitlines()):
                return "aborted-guard", "Ruta denegada en el diff completo"
            code, _ = command(
                [
                    sys.executable,
                    "-m",
                    "src.secrets_gate",
                    "--tracked",
                    "--root",
                    str(worktree.path),
                ],
                repo,
            )
            if code != 0:
                return "aborted-guard", "secrets_gate rechazó el índice completo"
            code, diff_text = command(
                ["git", "diff", f"{worktree.base_sha}..{sha.strip()}"], worktree.path
            )
            if code != 0:
                return "aborted-guard", "No se pudo leer el diff completo"
            if has_added_bypass_marker(diff_text):
                return "aborted-guard", "Marcador secrets-gate: allow agregado"
            verdict, findings = diff_guard.analyze_diff(diff_text)
            steps.append(("diff_guard full diff", 1 if findings else 0))
            details.append({"full_diff_verdict": verdict, "findings": len(findings)})
            if findings:
                return "aborted-guard", "diff_guard rechazó el diff completo"
            gate_checkout = state / f"lane-gate-{run_id}-{attempt}"
            code, _ = command(
                ["git", "worktree", "add", "--detach", str(gate_checkout), sha.strip()],
                repo,
            )
            if code != 0:
                return "aborted-guard", "No se pudo crear checkout de verificación"
            verify = [
                sys.executable,
                "-m",
                "src.worker_verify",
                "--repo",
                str(gate_checkout),
                "--branch",
                worktree.branch,
                "--commit",
                sha.strip(),
                "--timeout",
                str(max(1, int(min(600, deadline - clock())))),
                "--",
                sys.executable,
                "-m",
                "src.local_ci",
                "--fast",
                "--repo",
                str(gate_checkout),
            ]
            try:
                code, _ = command(verify, gate_checkout)
            finally:
                remove_argv = ["git", "worktree", "remove", str(gate_checkout)]
                try:
                    remove_code, remove_output = runner(remove_argv, repo)
                except (OSError, subprocess.SubprocessError) as exc:
                    remove_code, remove_output = 1, str(exc)
                steps.append((" ".join(remove_argv), remove_code))
                details.append(
                    {
                        "argv": remove_argv,
                        "exit_code": remove_code,
                        "output_excerpt": remove_output[:500],
                    }
                )
            if remove_code != 0:
                return "aborted-guard", "No se pudo retirar checkout de verificación"
            # F3 (advisor r3): delegate code ran inside the gate; if master moved
            # while it ran, something wrote to it before any review.
            moved_code, master_now = runner(["git", "rev-parse", "master"], repo)
            if moved_code != 0 or master_now.strip() != worktree.base_sha:
                return (
                    "aborted-master-tampered",
                    "master cambió durante la verificación; revisar el historial",
                )
            if code != 0:
                continue
            advisor_round += 1
            gate = advisor_gate(
                worktree,
                sha.strip(),
                brief.read_text(encoding="utf-8"),
                state,
                run_id,
                advisor_round,
                lane_spawn,
                min(ADVISOR_TIMEOUT_S, max(0, deadline - clock())),
            )
            details.append({"advisor_gate": gate, "advisor_round": advisor_round})
            code, advisor_sha = command(["git", "rev-parse", "HEAD"], worktree.path)
            status_code, advisor_status = command(
                ["git", "status", "--porcelain", "--untracked-files=all"], worktree.path
            )
            if (
                code != 0
                or advisor_sha.strip() != sha.strip()
                or status_code != 0
                or advisor_status.strip()
            ):
                keep_branch = True
                return "aborted-advisor-mutated", "Advisor modificó el worktree"
            if gate["verdict"] == "CHANGES" and advisor_round == 1:
                brief.write_text(
                    brief.read_text(encoding="utf-8")
                    + "\n\nAdvisor findings to repair:\n"
                    + "\n".join(
                        "    " + line
                        for item in gate["findings"]
                        for line in item.splitlines()
                    ),
                    encoding="utf-8",
                )
                continue
            if gate["verdict"] == "CHANGES" and advisor_round == 2:
                council_brief = state / f"lane-council-{run_id}.md"
                council_brief.write_text(
                    f"# Lane {run_id}: integrate or discard\n\n"
                    "Options: integrate vs discard\n\n"
                    f"Evidence: {json.dumps([item for item in details if 'advisor_gate' in item or 'branch_sha' in item], ensure_ascii=False)}\n\n"
                    "Reversible default: discard\n",
                    encoding="utf-8",
                )
                try:
                    council_code, council_entry = command(
                        [
                            sys.executable,
                            "-m",
                            "src.council",
                            "--json",
                            "--brief-file",
                            str(council_brief),
                            "--level",
                            "complejo",
                            "--author",
                            "codex",
                        ],
                        repo,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    council_code, council_entry = 3, f"Council failed: {exc}"
                details.append(
                    {"council_entry": council_entry, "council_exit": council_code}
                )
                try:
                    council_result = json.loads(council_entry)
                except (ValueError, TypeError):
                    council_result = {}
                if (
                    council_code != 0
                    or not isinstance(council_result, dict)
                    or council_result.get("status") != "accepted"
                    or council_result.get("winner") != "integrate"
                ):
                    return "discarded", "Council no decidió integrar"
            elif gate["verdict"] != "APPROVE":
                return "advisor-rejected", str(gate.get("reason", "advisor rejected"))
            code, head_branch = command(
                ["git", "symbolic-ref", "--short", "HEAD"], repo
            )
            if code != 0 or head_branch.strip() != "master":
                keep_branch = True
                return "aborted-master-moved", "Checkout principal no está en master"
            code, master_sha = command(["git", "rev-parse", "master"], repo)
            if code != 0 or master_sha.strip() != worktree.base_sha:
                keep_branch = True
                return "aborted-master-moved", "master avanzó; rama conservada"
            code, current = command(["git", "rev-parse", "HEAD"], repo)
            if code != 0 or current.strip() != worktree.base_sha:
                keep_branch = True
                return "aborted-master-moved", "master avanzó; rama conservada"
            code, fresh_status = command(
                ["git", "status", "--porcelain", "--untracked-files=all"], repo
            )
            if code != 0 or fresh_status.strip():
                keep_branch = True
                return (
                    "aborted-dirty-main",
                    "Checkout principal modificado antes del merge",
                )
            code, _ = command(["git", "merge", "--ff-only", sha.strip()], repo)
            if code != 0:
                keep_branch = True
                return "aborted-merge", "ff-only falló; rama conservada"
            decision, reason = "integrated", "Verificación y advisor aprobados"
            break
        return decision, reason
    except TimeoutError:
        return "aborted-deadline", "Límite de 60 minutos agotado"
    finally:
        # A failed remove leaves the branch and worktree available for inspection.
        try:
            code, _ = runner(["git", "worktree", "remove", str(worktree.path)], repo)
        except Exception as exc:
            code = 1
            details.append({"cleanup_error": f"{type(exc).__name__}: {exc}"})
        steps.append(("git worktree remove", code))
        details.append(
            {
                "argv": ["git", "worktree", "remove", str(worktree.path)],
                "exit_code": code,
            }
        )
        if code == 0 and decision != "integrated" and not keep_branch:
            try:
                branch_code, _ = runner(["git", "branch", "-d", worktree.branch], repo)
            except Exception as exc:
                branch_code = 1
                details.append({"cleanup_error": f"{type(exc).__name__}: {exc}"})
            steps.append(("git branch -d", branch_code))
            details.append(
                {"branch_delete_exit": branch_code, "branch_kept": branch_code != 0}
            )


def run_lane(
    mode: str,
    state: Path,
    repo: Path,
    *,
    dry_run: bool = False,
    runner: Runner = run_command,
    quota: Callable[[], dict[str, object]] = current_quota,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    state.mkdir(parents=True, exist_ok=True)
    day = date.today().isoformat()
    run_id = uuid.uuid4().hex[:12]
    steps: list[tuple[str, int | None]] = []
    details: list[dict[str, object]] = []
    deadline = clock() + LANE_DEADLINE_S
    with (state / "lane.lock").open("a+b") as lock:
        try:
            file_lock.lock_exclusive(lock.fileno(), blocking=False)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            write_report(
                state,
                mode,
                day,
                run_id,
                "skipped-lock",
                "Otro carril mantiene el lock",
                steps,
            )
            return 0
        try:
            try:
                usage = quota()
                if (
                    not isinstance(usage.get("width"), int)
                    or usage["width"] <= 0
                    or usage.get("codex_status") in ("BLOCKED", "HIGH_USAGE")
                ):
                    decision, reason = (
                        "skipped-quota",
                        "Ancho cero o Codex sin cuota disponible",
                    )
                else:
                    code, status = runner(
                        ["git", "status", "--porcelain", "--untracked-files=all"], repo
                    )
                    steps.append(("git status", code))
                    dirty = [
                        line
                        for line in status.splitlines()
                        if not (
                            line.startswith("?? .frankenbrain/")
                            or line.startswith("?? .claude/")
                        )
                    ]
                    if code != 0:
                        decision, reason = (
                            "aborted-git-status",
                            "No se pudo consultar git status",
                        )
                    elif dirty:
                        decision, reason = (
                            "aborted-dirty-main",
                            "Checkout principal con cambios",
                        )
                    else:
                        code, listing = runner(
                            ["git", "worktree", "list", "--porcelain"], repo
                        )
                        steps.append(("git worktree list", code))
                        if code != 0:
                            decision, reason = (
                                "aborted-worktree-list",
                                "No se pudo listar worktrees",
                            )
                        elif any(
                            Path(line[9:])
                            .resolve()
                            .is_relative_to((repo / ".frankenbrain" / "lane").resolve())
                            for line in listing.splitlines()
                            if line.startswith("worktree ")
                        ):
                            decision, reason = (
                                "aborted-leftover-worktree",
                                "Queda un worktree de carril",
                            )
                        elif mode == "repair":
                            decision, reason = weekly_result(state)
                        else:
                            decision, reason = (
                                "noop",
                                "Learning queda reservado para el paso 2",
                            )
            except Exception as exc:
                decision, reason = (
                    "aborted-error",
                    f"Error de precondición: {type(exc).__name__}: {exc}",
                )
            if decision == "repair" and dry_run:
                reason += "; selección en dry-run, sin crear worktree"
            elif decision == "repair":
                try:
                    decision, reason = repair_lane(
                        state,
                        repo,
                        day,
                        run_id,
                        runner,
                        steps,
                        details,
                        deadline,
                        clock,
                    )
                except TimeoutError:
                    decision, reason = (
                        "aborted-deadline",
                        "Límite de 60 minutos agotado",
                    )
                except Exception as exc:
                    decision, reason = (
                        "aborted-error",
                        f"Error de carril: {type(exc).__name__}: {exc}",
                    )
            write_report(state, mode, day, run_id, decision, reason, steps, details)
            return (
                0
                if decision
                in ("noop", "repair", "skipped-quota", "skipped-lock", "integrated")
                else 1
            )
        finally:
            file_lock.unlock(lock.fileno())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("repair", "learning"), required=True)
    parser.add_argument("--state-dir", type=Path, default=None)
    parser.add_argument("--repo", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    repo = args.repo
    if repo is None:
        checkout = Path(__file__).resolve().parents[1]
        code, listing = run_command(
            ["git", "worktree", "list", "--porcelain"], checkout
        )
        if code != 0 or not listing.startswith("worktree "):
            parser.error("No se pudo localizar el checkout principal")
        repo = Path(listing.splitlines()[0][9:])
    return run_lane(
        args.mode, args.state_dir or default_state_dir(), repo, dry_run=args.dry_run
    )


if __name__ == "__main__":
    raise SystemExit(main())
