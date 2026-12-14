"""One command that answers "is this thing set up, and if not, what is wrong".

The pieces to check already existed -- ``vault_links``, ``navi_drift``,
``command_drift_guard``, ``black``, ``pytest`` -- but each had to be run and
interpreted separately, and none of them says anything about *which* vault you
are pointed at. Getting a straight answer meant running five commands and
holding the result in your head.

Every failing check carries a remedy. A status line that reports a problem
without saying what to type about it has moved the work, not done it.

This is diagnosis only: it never writes, installs, or repairs. A command that
quietly fixes things is a command you cannot use to find out what is broken.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from src.graph_freshness import check_freshness
from src.key_leases import expired_leases
from src.vault_resolve import describe_resolution
from src.workspace import declared_vault

GRAPH_RELATIVE_PATH = Path(".frankenbrain") / "graph.json"
DESCRIPTOR_RELATIVE_PATH = Path(".frankenbrain") / "frankenbrain-workspace.yaml"
# D036: `git status` on the WSL /mnt/a mount took up to 5.15 s; ~3x headroom.
_GIT_TIMEOUT = 15


@dataclass(frozen=True)
class Check:
    """One inspected fact. *remedy* is what to type when ``ok`` is False.

    *coverage* (T09/M05) reports the observed universe behind the verdict, so
    "0 problems" carries its scope instead of implying a healthy system.
    """

    name: str
    ok: bool
    detail: str
    remedy: str | None = None
    coverage: str | None = None


def _check_vault(resolution: Resolution) -> Check:
    if resolution.problem is not None:
        return Check(
            name="vault",
            ok=False,
            detail=f"{resolution.problem.cause} ({resolution.path})",
            remedy=f"export VAULT_ROOT=/path/to/vault  # source: {resolution.source}",
        )
    return Check(
        name="vault",
        ok=True,
        detail=f"{resolution.path}  (from {resolution.source})",
    )


def _check_graph(vault: Path | None) -> Check:
    if vault is None:
        return Check("graph", False, "skipped: no usable vault", "fix the vault first")

    graph = vault / GRAPH_RELATIVE_PATH
    result = check_freshness(vault, graph)
    remedy = f"python -m src.vault_graph --vault {vault}"
    if result.status == "fresh":
        coverage = f"graph checked against {result.notes_measured} note(s)"
        return Check("graph", True, f"fresh: {result.reason}", coverage=coverage)
    return Check("graph", False, f"{result.status}: {result.reason}", remedy)


def _check_vault_git(vault: Path | None) -> Check:
    if vault is None:
        return Check("vault-git", False, "skipped: no usable vault", None)
    try:
        completed = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(vault), "status", "--porcelain"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return Check(
            "vault-git",
            False,
            f"git status timed out after {_GIT_TIMEOUT} s",
            f"time git --no-optional-locks -C {vault} status --porcelain",
        )
    except (OSError, subprocess.SubprocessError):
        return Check("vault-git", False, "git unavailable", "install git")
    if completed.returncode != 0:
        return Check(
            "vault-git",
            False,
            "not a git repository",
            f"git -C {vault} init",
        )
    dirty = [line for line in completed.stdout.splitlines() if line.strip()]
    if dirty:
        return Check(
            "vault-git",
            True,
            f"{len(dirty)} uncommitted change(s)",
        )
    return Check("vault-git", True, "clean")


def _check_descriptor(root: Path, vault: Path | None, source: str) -> Check:
    """The descriptor is the source of truth for the default vault (B19/M2).

    An explicit override (``--vault`` or ``VAULT_ROOT``) is the documented
    remedy for drift, so it is not reported as a problem.
    """
    descriptor = root / DESCRIPTOR_RELATIVE_PATH
    if not descriptor.exists():
        return Check(
            "workspace-descriptor",
            True,
            "absent (default vault falls back to the legacy path)",
        )
    if source in ("--vault", "VAULT_ROOT"):
        return Check("workspace-descriptor", True, f"overridden by {source}")

    declared = declared_vault(root)
    if declared is None:
        return Check(
            "workspace-descriptor",
            False,
            "unreadable or malformed",
            "fix .frankenbrain/frankenbrain-workspace.yaml",
        )
    if vault is not None and declared == vault:
        return Check("workspace-descriptor", True, "agrees with the resolved vault")
    return Check(
        "workspace-descriptor",
        False,
        f"declares {declared}, but the resolved vault is {vault}",
        "edit .frankenbrain/frankenbrain-workspace.yaml or export VAULT_ROOT",
    )


def _check_key_leases() -> Check | None:
    """Warn about expired temporary-key leases; silent when there are none."""
    expired = expired_leases()
    if not expired:
        return None
    names = ", ".join(str(e.get("name")) for e in expired)
    return Check(
        "key-leases",
        False,
        f"{len(expired)} expired lease(s): {names}",
        "revoke at the provider, then: python -m src.key_leases revoke NAME",
    )


def collect_checks(vault: str | None = None, root: Path | None = None) -> list[Check]:
    """Run every check. Never raises: a broken vault is a finding, not a crash."""
    # The core, not the working directory: `fbk status` runs from anywhere.
    root = Path(root).resolve() if root else Path(__file__).resolve().parent.parent
    resolution = describe_resolution(vault)
    resolved = resolution.path if resolution.problem is None else None
    checks = [
        _check_vault(resolution),
        _check_graph(resolved),
        _check_vault_git(resolved),
        _check_descriptor(root, resolved, resolution.source),
    ]
    leases = _check_key_leases()
    if leases is not None:
        checks.append(leases)
    return checks


def format_report(checks: Sequence[Check]) -> str:
    failed = [c for c in checks if not c.ok]

    lines = []
    for check in checks:
        mark = "ok  " if check.ok else "FAIL"
        lines.append(f"  [{mark}] {check.name:<22} {check.detail}")
        if not check.ok and check.remedy:
            lines.append(f"           -> {check.remedy}")

    covered = [c.coverage for c in checks if c.coverage]
    if covered:
        lines.append(f"\nCoverage: {'; '.join(covered)}")

    if failed:
        lines.append(f"\n{len(failed)} of {len(checks)} check(s) need attention.")
    else:
        lines.append(f"\n0 problems. {len(checks)} check(s) ready.")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report how the frankenbrain environment is set up."
    )
    parser.add_argument(
        "--vault", default=None, help="Vault root. Overrides VAULT_ROOT."
    )
    parser.add_argument(
        "--root", default=None, help="Core repository root (default: this core)."
    )
    args = parser.parse_args(argv)

    root = Path(args.root) if args.root else None
    checks = collect_checks(vault=args.vault, root=root)
    print(format_report(checks))
    return 1 if any(not c.ok for c in checks) else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
