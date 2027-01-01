"""Run the local mechanical Done gate and report every check."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

FAST_TESTS = (
    "tests/test_local_ci.py",
    "tests/test_privacy_guard.py",
    "tests/test_security_check.py",
    "tests/test_skill_quality_gates.py",
    "tests/test_skill_router.py",
    "tests/test_learn_collect.py",
    "tests/test_lesson_memory.py",
    "tests/test_vault_search.py",
    "tests/test_pc_health_audit.py",
)


@dataclass(frozen=True)
class Check:
    name: str
    status: str
    command: list[str] | None
    output: str = ""
    fix: str | None = None


def _display(command: list[str]) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(command)
    return shlex.join(command)


# A tool that exits 0 (or pytest's 5) but executed nothing is not green. Markers
# are explicit per tool, so a quiet-but-real run is never reclassified.
# Deliberately NOT NO_COVERAGE: secrets-gate (empty index is normal), diff-guard
# (empty diff is PASS) and lesson-memory content (an empty store is valid).
_ZERO_MARKERS: dict[str, re.Pattern[str]] = {
    "vault-links": re.compile(r"Audited 0 note\(s\)"),
    "black": re.compile(r"No Python files are present to be formatted"),
    "pytest": re.compile(r"no tests ran|collected 0 items|\b0 selected"),
}


def _run(
    name: str,
    command: list[str],
    repo: Path,
    fix: str,
    *,
    zero_ok_codes: tuple[int, ...] = (),
) -> Check:
    try:
        result = subprocess.run(
            command,
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        output = "\n".join(
            part for part in (result.stdout.strip(), result.stderr.strip()) if part
        )
        marker = _ZERO_MARKERS.get(name)
        empty = bool(marker and marker.search(output))
        if result.returncode in zero_ok_codes or (result.returncode == 0 and empty):
            return Check(name, "NO_COVERAGE", command, output, fix)
        if result.returncode == 0:
            return Check(name, "PASS", command, output)
        return Check(name, "FAIL", command, output, fix)
    except OSError as exc:
        return Check(name, "FAIL", command, str(exc), fix)


def _lesson_memory(python: str, store: Path, repo: Path) -> Check:
    command = [python, "-m", "src.lesson_memory", "--store", str(store), "--validate"]
    if not store.is_file():
        # --validate reports OK for a missing store: it validated nothing.
        return Check(
            "lesson-memory",
            "NO_COVERAGE",
            command,
            f"store not found: {store}",
            "create the store or pass the right --vault",
        )
    return _run("lesson-memory", command, repo, _display(command))


def _harvest_check(
    name: str, module: str, flag: str, path: Path, python: str, repo: Path
) -> Check:
    command = [python, "-m", module, flag, str(path), "--check"]
    if not path.is_file():
        # The validator would report INVALID anyway; a missing file is no coverage.
        return Check(
            name,
            "NO_COVERAGE",
            command,
            f"file not found: {path}",
            "create the file or pass the right --vault",
        )
    return _run(name, command, repo, _display(command))


def _interpreter(os_name: str = os.name) -> str:
    """Current interpreter. A POSIX venv links python to the system one, which
    lacks the venv dependencies, so symlinks are only resolved on Windows."""
    if os_name == "nt":
        return str(Path(sys.executable).resolve())
    return os.path.abspath(sys.executable)


def run_checks(repo: Path, vault: Path, mode: str) -> list[Check]:
    python = _interpreter()
    black_name = "black.exe" if os.name == "nt" else "black"
    black_path = Path(python).with_name(black_name)
    black_cmd = [str(black_path)] if black_path.is_file() else [python, "-m", "black"]
    store = vault / "10_Specs" / "arquitectura" / "lesson-memory.json"
    checks = [
        _run(
            "vault-links",
            [python, "-m", "src.vault_links", "--vault", str(vault)],
            repo,
            _display([python, "-m", "src.vault_links", "--vault", str(vault)]),
        ),
        _lesson_memory(python, store, repo),
        _run(
            "black",
            [*black_cmd, "--check", "src", "tests"],
            repo,
            _display([*black_cmd, "src", "tests"]),
        ),
        _run(
            "secrets-gate",
            [python, "-m", "src.secrets_gate", "--staged", "--root", str(repo)],
            repo,
            _display(
                [python, "-m", "src.secrets_gate", "--staged", "--root", str(repo)]
            ),
        ),
        _run(
            "security-check",
            [python, "-m", "src.security_check", "--offline", "--repo", str(repo)],
            repo,
            _display(
                [python, "-m", "src.security_check", "--offline", "--repo", str(repo)]
            ),
        ),
    ]
    diff_command = [python, "-m", "src.diff_guard", "--root", str(repo)]
    if (repo / "src" / "diff_guard.py").is_file():
        checks.append(_run("diff-guard", diff_command, repo, _display(diff_command)))
    else:
        checks.append(Check("diff-guard", "SKIP", None, "src/diff_guard.py is absent"))

    privacy_command = [python, "-m", "src.privacy_guard", "--root", str(repo)]
    checks.append(
        _run("privacy-guard", privacy_command, repo, _display(privacy_command))
    )

    arquitectura = vault / "10_Specs" / "arquitectura"
    checks.append(
        _harvest_check(
            "harvest-ledger",
            "src.harvest_ip_ledger",
            "--ledger",
            arquitectura / "harvest-ip-ledger.json",
            python,
            repo,
        )
    )
    checks.append(
        _harvest_check(
            "harvest-manifest",
            "src.harvest_manifest",
            "--manifest",
            arquitectura / "harvest-manifest.json",
            python,
            repo,
        )
    )

    # Measured ~2 s warm (11.6 s on the first cold run), so it runs in --fast.
    # Exit 2 = a gate is NO_MEDIBLE: nothing failed, but it is not a PASS.
    gate_command = [python, "-m", "src.measurable_gate", "--vault", str(vault)]
    checks.append(
        _run(
            "measurable-gate",
            gate_command,
            repo,
            _display(gate_command),
            zero_ok_codes=(2,),
        )
    )

    tests = ["tests/", "-q"] if mode == "full" else list(FAST_TESTS)
    if mode == "fast" and (repo / "tests" / "test_diff_guard.py").is_file():
        tests.append("tests/test_diff_guard.py")
    pytest_command = [python, "-m", "pytest", *tests]
    checks.append(
        _run(
            "pytest",
            pytest_command,
            repo,
            _display(pytest_command),
            zero_ok_codes=(5,),
        )
    )
    return checks


def _safe_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")


def _print_table(checks: list[Check], mode: str) -> None:
    _safe_stdout()
    print(f"Local CI ({mode})")
    print(f"{'CHECK':<16} STATUS")
    for check in checks:
        print(f"{check.name:<16} {check.status}")
        if check.status in ("FAIL", "NO_COVERAGE"):
            if check.output:
                print(f"  {check.output.replace(chr(10), chr(10) + '  ')}")
            print(f"  fix: {check.fix}")
    passed = sum(check.status == "PASS" for check in checks)
    failed = sum(check.status == "FAIL" for check in checks)
    skipped = sum(check.status == "SKIP" for check in checks)
    no_cov = sum(check.status == "NO_COVERAGE" for check in checks)
    print(
        f"Summary: {passed} PASS, {failed} FAIL, {no_cov} NO_COVERAGE, "
        f"{skipped} SKIP"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run every local Done gate.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fast", action="store_true", help="Run the focused core tests.")
    mode.add_argument("--full", action="store_true", help="Run the full test suite.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON.")
    parser.add_argument(
        "--repo", type=Path, default=Path(__file__).resolve().parent.parent
    )
    parser.add_argument("--vault", type=Path)
    args = parser.parse_args(argv)

    repo = args.repo.resolve()
    vault = (args.vault or Path(os.environ.get("VAULT_ROOT", repo / "vault"))).resolve()
    selected_mode = "full" if args.full else "fast"
    checks = run_checks(repo, vault, selected_mode)
    ok = all(check.status not in ("FAIL", "NO_COVERAGE") for check in checks)
    _safe_stdout()
    if args.json:
        print(
            json.dumps(
                {
                    "ok": ok,
                    "mode": selected_mode,
                    "checks": [asdict(check) for check in checks],
                },
                ensure_ascii=False,
            )
        )
    else:
        _print_table(checks, selected_mode)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
