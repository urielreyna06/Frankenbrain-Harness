"""Deterministic security check for local repo, dependencies, and remote GitHub alerts.

Covers three layers without modifying installed environments or auto-remediating:
1. Local repo (offline): tracked secrets via ``src.secrets_gate`` and Python AST SAST.
2. Dependencies (online, $0): pinned ``requirements.txt`` packages checked against OSV.dev.
3. Remote repo (online, $0, read-only): GitHub Dependabot, Secret Scanning, and Code
   Scanning open alerts via ``gh api``. Disabled endpoints report ``NOT_ENABLED``.

Also supports ``--safe-pull`` (``git fetch`` -> scan ``FETCH_HEAD`` -> ``git merge`` only
if PASS) and optional local Ollama summarization (``--summarize --model qwen3.5:4b``)
that never alters the deterministic PASS/FAIL verdict.
"""

from __future__ import annotations

import argparse
import ast
import datetime as dt
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from src import secrets_gate

OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
OSV_BATCH_URL = "https://api.osv.dev/v1/querybatch"
ALLOW_MARKER = "security-check: allow"

_PINNED_REQ_RE = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*==\s*([A-Za-z0-9._+!-]+)"
)
_GH_REMOTE_RE = re.compile(
    r"(?:github\.com[:/])([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$"
)
_SAFE_YAML_LOADERS = frozenset({"SafeLoader", "CSafeLoader", "BaseLoader"})
_SUBPROCESS_CALLS = frozenset(
    {
        "run",
        "Popen",
        "call",
        "check_call",
        "check_output",
        "getoutput",
        "getstatusoutput",
    }
)


@dataclass(frozen=True)
class SastFinding:
    path: str
    line: int
    rule: str
    message: str


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str  # PASS | FAIL | NOT_ENABLED | UNAVAILABLE | SKIP
    summary: str
    findings: list[dict[str, Any]]


def _run_git(repo: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _call_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _kwarg(call: ast.Call, name: str) -> ast.AST | None:
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def scan_python_ast(source: str, path: str) -> list[SastFinding]:
    """Scan Python source for high-confidence dangerous patterns."""
    lines = source.splitlines()
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return [
            SastFinding(
                path=path,
                line=exc.lineno or 1,
                rule="SEC000",
                message=f"SyntaxError while scanning Python file: {exc.msg}",
            )
        ]

    findings: list[SastFinding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        lineno = getattr(node, "lineno", 1)
        raw_line = lines[lineno - 1] if 1 <= lineno <= len(lines) else ""
        if ALLOW_MARKER in raw_line:
            continue

        name = _call_name(node.func)
        short = name.split(".")[-1] if name else ""

        if name in ("eval", "exec"):
            findings.append(
                SastFinding(
                    path, lineno, "SEC101", f"Dynamic code execution via {name}()"
                )
            )
        elif name in ("os.system", "os.popen"):
            findings.append(
                SastFinding(
                    path, lineno, "SEC102", f"Shell command execution via {name}()"
                )
            )
        elif name.startswith("subprocess.") and short in _SUBPROCESS_CALLS:
            shell_arg = _kwarg(node, "shell")
            if isinstance(shell_arg, ast.Constant) and shell_arg.value is True:
                findings.append(
                    SastFinding(
                        path, lineno, "SEC103", f"{name}() called with shell=True"
                    )
                )
        elif name == "yaml.load":
            loader = _kwarg(node, "Loader")
            loader_name = _call_name(loader).split(".")[-1] if loader else ""
            if loader_name not in _SAFE_YAML_LOADERS:
                findings.append(
                    SastFinding(
                        path,
                        lineno,
                        "SEC104",
                        "yaml.load() without SafeLoader/BaseLoader",
                    )
                )
        elif name in ("pickle.load", "pickle.loads", "marshal.load", "marshal.loads"):
            findings.append(
                SastFinding(
                    path, lineno, "SEC105", f"Unsafe deserialization via {name}()"
                )
            )
        elif name == "tempfile.mktemp":
            findings.append(
                SastFinding(
                    path, lineno, "SEC106", "Insecure temporary file via mktemp()"
                )
            )
        elif name == "ssl._create_unverified_context":
            findings.append(
                SastFinding(
                    path, lineno, "SEC107", "TLS certificate verification disabled"
                )
            )
        elif short == "extractall":
            if _kwarg(node, "filter") is None:
                findings.append(
                    SastFinding(
                        path,
                        lineno,
                        "SEC108",
                        "extractall() without explicit filter argument",
                    )
                )

        verify_arg = _kwarg(node, "verify")
        if isinstance(verify_arg, ast.Constant) and verify_arg.value is False:
            findings.append(
                SastFinding(
                    path, lineno, "SEC107", "TLS verification disabled (verify=False)"
                )
            )

    return findings


def check_local_sast(repo: Path, *, ref: str | None = None) -> CheckResult:
    """Run AST SAST across ``src/**/*.py`` on disk or inside a git ref."""
    findings: list[SastFinding] = []
    scanned = 0

    if ref:
        listed = _run_git(repo, ["ls-tree", "-r", "--name-only", ref, "--", "src"])
        if listed.returncode != 0:
            return CheckResult(
                "sast",
                "FAIL",
                f"git ls-tree failed for {ref}: {listed.stderr.strip()}",
                [],
            )
        for rel in listed.stdout.splitlines():
            if not rel.endswith(".py"):
                continue
            blob = _run_git(repo, ["show", f"{ref}:{rel}"])
            if blob.returncode != 0:
                continue
            scanned += 1
            findings.extend(scan_python_ast(blob.stdout, rel))
    else:
        src_dir = repo / "src"
        if src_dir.is_dir():
            for file_path in sorted(src_dir.rglob("*.py")):
                rel = file_path.relative_to(repo).as_posix()
                try:
                    source = file_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                scanned += 1
                findings.extend(scan_python_ast(source, rel))

    if scanned == 0:
        return CheckResult("sast", "SKIP", "No Python files under src/ to scan", [])
    status = "FAIL" if findings else "PASS"
    summary = f"Scanned {scanned} Python file(s); {len(findings)} finding(s)"
    return CheckResult("sast", status, summary, [asdict(f) for f in findings])


def check_local_secrets(repo: Path, *, ref: str | None = None) -> CheckResult:
    """Scan tracked files on disk (working tree) or changed files in ``ref``."""
    if not ref:
        listed = _run_git(repo, ["ls-files"])
        if listed.returncode != 0:
            return CheckResult(
                "secrets", "FAIL", f"git ls-files failed: {listed.stderr.strip()}", []
            )
        paths = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
        findings: list[dict[str, Any]] = []
        scanned = 0
        skipped = 0
        for rel in paths:
            file_path = repo / rel
            if not file_path.is_file():
                skipped += 1
                continue
            try:
                raw = file_path.read_bytes()
            except OSError:
                skipped += 1
                continue
            if len(raw) > secrets_gate.MAX_BYTES or b"\x00" in raw:
                skipped += 1
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                skipped += 1
                continue
            scanned += 1
            for finding in secrets_gate.scan_text(text, rel):
                findings.append(asdict(finding))
        status = "FAIL" if findings else "PASS"
        summary = (
            f"Scanned {scanned} working-tree tracked file(s); "
            f"{len(findings)} finding(s), {skipped} skipped"
        )
        return CheckResult("secrets", status, summary, findings)

    diff = _run_git(repo, ["diff", "--name-only", "--diff-filter=ACMR", f"HEAD..{ref}"])
    if diff.returncode != 0:
        return CheckResult(
            "secrets",
            "FAIL",
            f"git diff HEAD..{ref} failed: {diff.stderr.strip()}",
            [],
        )
    paths = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    findings = []
    scanned = 0
    skipped = 0
    for rel in paths:
        blob = subprocess.run(
            ["git", "show", f"{ref}:{rel}"],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        if blob.returncode != 0:
            skipped += 1
            continue
        raw = blob.stdout
        if len(raw) > secrets_gate.MAX_BYTES or b"\x00" in raw:
            skipped += 1
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            skipped += 1
            continue
        scanned += 1
        for finding in secrets_gate.scan_text(text, rel):
            findings.append(asdict(finding))
    status = "FAIL" if findings else "PASS"
    summary = (
        f"Scanned {scanned} incoming file(s) in {ref}; "
        f"{len(findings)} finding(s), {skipped} skipped"
    )
    return CheckResult("secrets", status, summary, findings)


def parse_pinned_requirements(text: str) -> list[tuple[str, str]]:
    """Return ``(package, version)`` pairs for pinned lines in requirements text."""
    packages: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = _PINNED_REQ_RE.match(line)
        if match:
            packages.append((match.group(1), match.group(2)))
    return packages


WAIVER_REL_PATH = Path("config") / "security-ignore.json"


def _load_waivers(
    repo: Path, *, today: dt.date | None = None
) -> tuple[dict[tuple[str, str, str], dict[str, Any]], list[str]]:
    """Load audited, expiring CVE waivers. Returns ``(active_map, errors)``."""
    waiver_path = repo / WAIVER_REL_PATH
    if not waiver_path.is_file():
        return {}, []
    try:
        raw = json.loads(waiver_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, [f"Malformed {WAIVER_REL_PATH.as_posix()}: {exc}"]

    entries = raw.get("waivers") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        return {}, [
            f"Invalid {WAIVER_REL_PATH.as_posix()}: expected list or {{waivers: [...]}}"
        ]

    ref_date = today or dt.datetime.now(dt.timezone.utc).date()
    active: dict[tuple[str, str, str], dict[str, Any]] = {}
    errors: list[str] = []
    required = ("id", "package", "version", "reason", "expires_at")
    for idx, item in enumerate(entries):
        if not isinstance(item, dict) or any(not item.get(k) for k in required):
            errors.append(f"Waiver #{idx} missing required fields {required}")
            continue
        try:
            exp = dt.date.fromisoformat(str(item["expires_at"]))
        except ValueError:
            errors.append(f"Waiver #{idx} invalid expires_at: {item['expires_at']}")
            continue
        if exp < ref_date:
            errors.append(
                f"Waiver expired for {item['id']} ({item['package']}=={item['version']}, expired {exp})"
            )
            continue
        key = (str(item["id"]), str(item["package"]).lower(), str(item["version"]))
        active[key] = item
    return active, errors


def check_dependency_cves(
    repo: Path,
    *,
    ref: str | None = None,
    opener: Any = urllib.request.urlopen,
    timeout: int = 15,
    today: dt.date | None = None,
) -> CheckResult:
    """Query OSV.dev batch API ($0) for pinned packages in ``requirements.txt``."""
    waivers, waiver_errors = _load_waivers(repo, today=today)
    if waiver_errors:
        return CheckResult(
            "deps-cve",
            "FAIL",
            f"Waiver validation failed: {'; '.join(waiver_errors)}",
            [{"error": err} for err in waiver_errors],
        )

    if ref:
        blob = _run_git(repo, ["show", f"{ref}:requirements.txt"])
        if blob.returncode != 0:
            return CheckResult("deps-cve", "SKIP", f"No requirements.txt in {ref}", [])
        req_text = blob.stdout
    else:
        req_path = repo / "requirements.txt"
        if not req_path.is_file():
            return CheckResult("deps-cve", "SKIP", "requirements.txt not found", [])
        req_text = req_path.read_text(encoding="utf-8", errors="replace")

    packages = parse_pinned_requirements(req_text)
    if not packages:
        return CheckResult(
            "deps-cve", "SKIP", "No pinned packages in requirements.txt", []
        )

    payload = {
        "queries": [
            {"version": version, "package": {"name": name, "ecosystem": "PyPI"}}
            for name, version in packages
        ]
    }
    request = urllib.request.Request(
        OSV_BATCH_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "fbk-security-check",
        },
        method="POST",
    )
    try:
        with opener(request, timeout=timeout) as response:
            data = json.load(response)
    except (OSError, TimeoutError, ValueError, urllib.error.URLError) as exc:
        return CheckResult(
            "deps-cve",
            "UNAVAILABLE",
            f"OSV.dev unreachable: {exc}",
            [],
        )

    results = data.get("results", [])
    findings: list[dict[str, Any]] = []
    waived: list[str] = []
    for (name, version), item in zip(packages, results):
        for vuln in item.get("vulns", []) or []:
            vuln_id = str(vuln.get("id", "UNKNOWN"))
            if (vuln_id, name.lower(), version) in waivers:
                waived.append(f"{vuln_id} ({name}=={version})")
                continue
            findings.append(
                {
                    "package": name,
                    "version": version,
                    "id": vuln_id,
                    "modified": str(vuln.get("modified", "")),
                }
            )
    status = "FAIL" if findings else "PASS"
    waived_note = f", {len(waived)} waived ({', '.join(waived)})" if waived else ""
    summary = (
        f"Checked {len(packages)} pinned package(s) via OSV.dev; "
        f"{len(findings)} active CVE(s){waived_note}"
    )
    return CheckResult("deps-cve", status, summary, findings)


def detect_github_repo(repo: Path) -> str | None:
    """Extract ``owner/repo`` from ``origin`` remote URL."""
    result = _run_git(repo, ["remote", "get-url", "origin"])
    if result.returncode != 0:
        return None
    match = _GH_REMOTE_RE.search(result.stdout.strip())
    return match.group(1) if match else None


def check_remote_github_alerts(
    repo: Path,
    *,
    github_repo: str | None = None,
    runner: Any = subprocess.run,
) -> list[CheckResult]:
    """Read open GitHub security alerts via ``gh api`` ($0, read-only)."""
    slug = github_repo or detect_github_repo(repo)
    if not slug:
        return [
            CheckResult(
                "remote-github",
                "SKIP",
                "No GitHub origin remote detected",
                [],
            )
        ]

    endpoints = (
        ("remote-dependabot", f"repos/{slug}/dependabot/alerts?state=open"),
        ("remote-secret-scanning", f"repos/{slug}/secret-scanning/alerts?state=open"),
        ("remote-code-scanning", f"repos/{slug}/code-scanning/alerts?state=open"),
    )
    results: list[CheckResult] = []
    for name, endpoint in endpoints:
        try:
            proc = runner(
                ["gh", "api", endpoint],
                cwd=repo,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except OSError as exc:
            results.append(
                CheckResult(name, "UNAVAILABLE", f"gh not available: {exc}", [])
            )
            continue

        combined = f"{proc.stdout}\n{proc.stderr}".lower()
        if proc.returncode != 0:
            if "disabled" in combined or "not enabled" in combined:
                results.append(
                    CheckResult(
                        name,
                        "NOT_ENABLED",
                        f"Not enabled on {slug} (read-only check, $0)",
                        [],
                    )
                )
            else:
                msg = (proc.stderr or proc.stdout).strip().splitlines()[:1]
                results.append(
                    CheckResult(
                        name,
                        "UNAVAILABLE",
                        msg[0] if msg else f"gh api exited {proc.returncode}",
                        [],
                    )
                )
            continue

        try:
            alerts = json.loads(proc.stdout or "[]")
        except ValueError as exc:
            results.append(CheckResult(name, "UNAVAILABLE", f"Invalid JSON: {exc}", []))
            continue

        if not isinstance(alerts, list):
            results.append(
                CheckResult(name, "UNAVAILABLE", "Unexpected gh api response shape", [])
            )
            continue

        findings = [
            {
                "number": item.get("number"),
                "state": item.get("state", "open"),
                "severity": (
                    (item.get("security_advisory") or {}).get("severity")
                    or (item.get("rule") or {}).get("security_severity_level")
                    or "unknown"
                ),
            }
            for item in alerts
        ]
        status = "FAIL" if findings else "PASS"
        results.append(
            CheckResult(
                name,
                status,
                f"{len(findings)} open alert(s) on {slug}",
                findings,
            )
        )
    return results


def _aggregate_for_model(report: dict[str, Any]) -> dict[str, Any]:
    """Whitelist only safe metadata and counters for local Ollama inference."""
    return {
        "ok": report.get("ok"),
        "mode": report.get("mode"),
        "checks": [
            {
                "name": check["name"],
                "status": check["status"],
                "summary": check["summary"],
                "finding_count": len(check.get("findings", [])),
            }
            for check in report.get("checks", [])
        ],
    }


def summarize_report(
    report: dict[str, Any],
    *,
    model: str = "qwen3.5:4b",
    opener: Any = urllib.request.urlopen,
    timeout: int = 45,
) -> dict[str, Any]:
    """Ask local Ollama for a concise Spanish summary without altering the verdict."""
    payload = {
        "model": model,
        "stream": False,
        "options": {"num_ctx": 2048},
        "prompt": (
            "Resume brevemente en español este reporte determinista de seguridad. "
            "No cambies el veredicto ni sugieras acciones automáticas destructivas:\n"
            + json.dumps(_aggregate_for_model(report), ensure_ascii=False)
        ),
    }
    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener(request, timeout=timeout) as response:
            answer = json.load(response)
        summary = str(answer.get("response", "")).strip()
        if not summary:
            raise ValueError("Empty Ollama response")
        return {**report, "summary_status": f"ollama ({model})", "summary": summary}
    except (
        OSError,
        TimeoutError,
        ValueError,
        KeyError,
        TypeError,
        urllib.error.URLError,
    ):
        return {**report, "summary_status": "fallback_deterministic"}


def run_security_checks(
    repo: Path,
    *,
    offline: bool = False,
    strict_network: bool = False,
    ref: str | None = None,
    github_repo: str | None = None,
) -> dict[str, Any]:
    """Execute deterministic security checks and compute one overall verdict."""
    checks: list[CheckResult] = [
        check_local_secrets(repo, ref=ref),
        check_local_sast(repo, ref=ref),
    ]
    if not offline:
        checks.append(check_dependency_cves(repo, ref=ref))
        checks.extend(check_remote_github_alerts(repo, github_repo=github_repo))

    blocking_statuses = ("FAIL", "UNAVAILABLE") if strict_network else ("FAIL",)
    ok = all(check.status not in blocking_statuses for check in checks)
    return {
        "ok": ok,
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "mode": "offline" if offline else "full",
        "target_ref": ref or "working-tree",
        "checks": [asdict(check) for check in checks],
        "summary_status": "deterministic",
    }


def safe_pull(
    repo: Path,
    *,
    remote: str = "origin",
    branch: str | None = None,
    offline: bool = False,
    strict_network: bool = False,
    github_repo: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Fetch and scan ``FETCH_HEAD``; FAIL or UNAVAILABLE always blocks merging."""
    if not branch:
        head = _run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
        if head.returncode != 0 or not head.stdout.strip():
            return 1, {
                "ok": False,
                "mode": "safe-pull",
                "error": f"Unable to determine current branch: {head.stderr.strip()}",
                "checks": [],
            }
        branch = head.stdout.strip()

    fetch = _run_git(repo, ["fetch", remote, branch])
    if fetch.returncode != 0:
        return 1, {
            "ok": False,
            "mode": "safe-pull",
            "error": f"git fetch {remote} {branch} failed: {fetch.stderr.strip()}",
            "checks": [],
        }

    report = run_security_checks(
        repo,
        offline=offline,
        strict_network=True,
        ref="FETCH_HEAD",
        github_repo=github_repo,
    )
    report["mode"] = "safe-pull"
    report["remote"] = remote
    report["branch"] = branch

    unavailable = [c["name"] for c in report["checks"] if c["status"] == "UNAVAILABLE"]
    if unavailable:
        report["error"] = f"indeterminate: {', '.join(unavailable)}"

    if not report["ok"]:
        report["merged"] = False
        return 1, report

    merge = _run_git(repo, ["merge", "FETCH_HEAD"])
    if merge.returncode != 0:
        merge_head = _run_git(repo, ["rev-parse", "--git-path", "MERGE_HEAD"])
        mh_text = merge_head.stdout.strip()
        if merge_head.returncode == 0 and mh_text:
            mh_path = Path(mh_text)
            if not mh_path.is_absolute():
                mh_path = repo / mh_path
            if mh_path.exists():
                _run_git(repo, ["merge", "--abort"])
        report["ok"] = False
        report["merged"] = False
        report["error"] = f"git merge FETCH_HEAD failed: {merge.stderr.strip()}"
        return 1, report

    report["merged"] = True
    report["merge_output"] = merge.stdout.strip()
    return 0, report


def render_markdown(report: dict[str, Any]) -> str:
    """Render a clean Spanish Markdown report for terminal or scheduled output."""
    verdict = "PASS" if report.get("ok") else "FAIL"
    lines = [
        f"# Security Check ({report.get('mode', 'full')}) — {verdict}",
        "",
        f"- Fecha UTC: `{report.get('timestamp', 'n/d')}`",
        f"- Objetivo: `{report.get('target_ref', 'working-tree')}`",
        "",
        "| Check | Estado | Detalle |",
        "|---|---|---|",
    ]
    for check in report.get("checks", []):
        detail = str(check.get("summary", "")).replace("|", "/")
        lines.append(f"| {check['name']} | {check['status']} | {detail} |")

    for check in report.get("checks", []):
        findings = check.get("findings") or []
        if not findings:
            continue
        lines.extend(["", f"## Hallazgos: {check['name']}", ""])
        for item in findings[:50]:
            lines.append(f"- `{json.dumps(item, ensure_ascii=False)}`")

    if report.get("error"):
        lines.extend(["", f"**Error:** {report['error']}"])
    if report.get("mode") == "safe-pull":
        merged = "sí" if report.get("merged") else "no (bloqueado)"
        lines.extend(["", f"- Merge aplicado: **{merged}**"])

    lines.extend(
        ["", f"Estado del resumen: {report.get('summary_status', 'deterministic')}."]
    )
    if report.get("summary"):
        lines.extend(["", "## Resumen local (Ollama)", "", report["summary"]])
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo", type=Path, default=Path(__file__).resolve().parent.parent
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Run only offline local checks (secrets + AST SAST).",
    )
    parser.add_argument(
        "--strict-network",
        action="store_true",
        help="Treat UNAVAILABLE checks as failures (always enforced for --safe-pull).",
    )
    parser.add_argument(
        "--safe-pull",
        action="store_true",
        help="Run git fetch, scan FETCH_HEAD, and merge only on PASS.",
    )
    parser.add_argument(
        "--remote", default="origin", help="Git remote for --safe-pull."
    )
    parser.add_argument(
        "--branch", help="Git branch for --safe-pull (defaults to HEAD)."
    )
    parser.add_argument("--github-repo", help="Override owner/repo for gh api alerts.")
    parser.add_argument(
        "--summarize",
        action="store_true",
        help="Append an optional Spanish summary using local Ollama.",
    )
    parser.add_argument(
        "--model",
        default="qwen3.5:4b",
        help="Local Ollama model for --summarize (default: qwen3.5:4b).",
    )
    parser.add_argument("--out", type=Path, help="Write Markdown report to this path.")
    parser.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    if args.safe_pull:
        code, report = safe_pull(
            repo,
            remote=args.remote,
            branch=args.branch,
            offline=args.offline,
            strict_network=args.strict_network,
            github_repo=args.github_repo,
        )
    else:
        report = run_security_checks(
            repo,
            offline=args.offline,
            strict_network=args.strict_network,
            github_repo=args.github_repo,
        )
        code = 0 if report["ok"] else 1

    if args.summarize:
        report = summarize_report(report, model=args.model)

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(render_markdown(report), encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif not args.out:
        print(render_markdown(report), end="")

    return code


if __name__ == "__main__":
    sys.exit(main())
