"""Independent check of a worker's "done" claim (harvest routing IP-4).

The orchestrator never accepts ``worker_done`` on the worker's word. Given the
branch and commit the worker declares and the verify command it declares, this
re-checks them from outside: the branch exists in ``repo``, its tip equals the
declared commit, and the verify command, re-run in ``repo``, exits 0.

Fail closed: any problem (missing branch, other tip, non-zero exit, timeout,
unrunnable command) yields ``accepted=False`` with the reasons. Stdlib only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Sequence


@dataclass(frozen=True)
class Verdict:
    accepted: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


def verify_worker_done(
    repo: str,
    branch: str,
    commit: str,
    verify_argv: Sequence[str],
    *,
    timeout_s: int = 600,
) -> Verdict:
    """Re-check a worker's declared branch, commit and verify command."""
    reasons: list[str] = []
    try:
        tip = subprocess.run(
            [
                "git",
                "rev-parse",
                "--verify",
                "--quiet",
                f"refs/heads/{branch}^{{commit}}",
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return Verdict(False, ("git_unavailable",))
    tip_sha = tip.stdout.strip()
    if tip.returncode != 0 or not tip_sha:
        reasons.append("branch_missing")
    elif not commit or not tip_sha.startswith(commit.lower()):
        reasons.append("commit_mismatch")
    if not verify_argv:
        reasons.append("verify_command_missing")
    else:
        try:
            done = subprocess.run(
                list(verify_argv),
                cwd=repo,
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            if done.returncode != 0:
                reasons.append(f"verify_failed: exit {done.returncode}")
        except subprocess.TimeoutExpired:
            reasons.append("verify_timeout")
        except (OSError, subprocess.SubprocessError):
            reasons.append("verify_unrunnable")
    return Verdict(not reasons, tuple(reasons))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="worker_verify",
        description="Verify a worker's done claim: branch, commit, verify command.",
    )
    parser.add_argument("--repo", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("verify", nargs=argparse.REMAINDER, help="-- <verify argv>")
    args = parser.parse_args(argv)
    verify = args.verify[1:] if args.verify[:1] == ["--"] else args.verify
    verdict = verify_worker_done(
        args.repo, args.branch, args.commit, verify, timeout_s=args.timeout
    )
    print(json.dumps({"accepted": verdict.accepted, "reasons": list(verdict.reasons)}))
    return 0 if verdict.accepted else 1


if __name__ == "__main__":
    sys.exit(main())
