"""Scheduled zero-cost measurement of local Ollama draft models (D061).

Evaluates one or more local Ollama models against the last *N* commits in the
repository using :mod:`src.local_draft` (Conventional Commit draft + strict
retry validation). Never calls cloud models, never mutates git, and never
edits ``config/workload-routing.json``.

When ``--skip-if-unreachable`` is set (used by ``bin/fbk-scheduled.ps1``), an
offline Ollama daemon writes a JSON report with ``status: "ollama_unreachable"``
and exits 0 so scheduled healthchecks do not fail falsely when Ollama is idle.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src import local_draft as ld

DEFAULT_MODELS = ("qwen3:4b", "qwen2.5-coder:3b")
DEFAULT_COMMITS = 8
DEFAULT_TIMEOUT_S = 90.0
DEFAULT_PROBE_TIMEOUT_S = 3.0

Generator = Callable[[str, str, float], str]
CommitFetcher = Callable[[Path, int], list[tuple[str, str]]]
TagsProber = Callable[[float], list[str]]


@dataclass(frozen=True)
class CommitSample:
    sha: str
    first_ok: bool
    valid: bool
    retry: bool
    latency_s: float
    preview: str
    error: str = ""


def _tags_url() -> str:
    host = os.environ.get("OLLAMA_HOST", "").strip() or ld.DEFAULT_HOST
    if not host.startswith(("http://", "https://")):
        host = f"http://{host}"
    return f"{host.rstrip('/')}/api/tags"


def probe_ollama_models(timeout: float = DEFAULT_PROBE_TIMEOUT_S) -> list[str]:
    """Return installed Ollama model names, or raise :class:`OllamaUnreachable`."""
    req = urllib.request.Request(_tags_url(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        raise ld.OllamaUnreachable(str(exc)) from exc
    models = data.get("models")
    if not isinstance(models, list):
        return []
    return [
        str(m["name"])
        for m in models
        if isinstance(m, dict) and isinstance(m.get("name"), str)
    ]


def fetch_recent_commits(repo: Path, count: int) -> list[tuple[str, str]]:
    """Return ``[(short_sha, redacted_truncated_diff), ...]`` for recent commits."""
    if count < 1:
        raise ValueError("count must be positive")
    log = subprocess.run(
        ["git", "log", f"-{count}", "--format=%h"],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    shas = [s.strip() for s in log.stdout.splitlines() if s.strip()]
    samples: list[tuple[str, str]] = []
    for sha in shas:
        show = subprocess.run(
            ["git", "show", sha, "--stat", "-p", "--format="],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        diff, _ = ld.truncate(ld.redact(show.stdout), ld.MAX_DIFF_CHARS)
        samples.append((sha, diff))
    return samples


def measure_model(
    model: str,
    commits: list[tuple[str, str]],
    *,
    timeout: float = DEFAULT_TIMEOUT_S,
    generate_fn: Generator = ld.generate,
) -> dict[str, Any]:
    """Evaluate *model* on *commits* and return aggregate metrics + per-commit rows."""
    rows: list[CommitSample] = []
    for sha, diff in commits:
        started = time.monotonic()
        first_ok = valid = retry = False
        raw = ""
        err = ""
        try:
            raw = generate_fn(ld.build_prompt("commit", diff, False), model, timeout)
            cleaned = ld._clean("commit", raw)
            first_ok = valid = ld.validate("commit", cleaned)
            if not first_ok:
                retry = True
                raw = generate_fn(ld.build_prompt("commit", diff, True), model, timeout)
                cleaned = ld._clean("commit", raw)
                valid = ld.validate("commit", cleaned)
            preview = cleaned.splitlines()[0][:100] if cleaned else ""
        except Exception as exc:  # noqa: BLE001 - record per-sample error cleanly
            err = f"{type(exc).__name__}: {exc}"
            preview = ""
        rows.append(
            CommitSample(
                sha=sha,
                first_ok=first_ok,
                valid=valid,
                retry=retry,
                latency_s=round(time.monotonic() - started, 2),
                preview=preview,
                error=err,
            )
        )

    total = len(rows)
    valid_count = sum(1 for r in rows if r.valid)
    first_count = sum(1 for r in rows if r.first_ok)
    latencies = [r.latency_s for r in rows]
    return {
        "model": model,
        "commits": total,
        "valid": valid_count,
        "first_try_valid": first_count,
        "acceptance_rate": round(valid_count / total, 3) if total else 0.0,
        "first_try_rate": round(first_count / total, 3) if total else 0.0,
        "median_latency_s": (
            round(statistics.median(latencies), 2) if latencies else 0.0
        ),
        "samples": [asdict(r) for r in rows],
    }


def run_measurement(
    repo: Path,
    models: list[str],
    *,
    commits_count: int = DEFAULT_COMMITS,
    timeout: float = DEFAULT_TIMEOUT_S,
    probe_fn: TagsProber = probe_ollama_models,
    fetch_fn: CommitFetcher = fetch_recent_commits,
    generate_fn: Generator = ld.generate,
) -> dict[str, Any]:
    """Run measurement across *models* (or return unreachable report cleanly)."""
    base: dict[str, Any] = {
        "schema_version": "1",
        "date": date.today().isoformat(),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "requested_models": list(models),
        "commits_requested": commits_count,
    }
    try:
        installed = probe_fn(DEFAULT_PROBE_TIMEOUT_S)
    except ld.OllamaUnreachable as exc:
        return {
            **base,
            "status": "ollama_unreachable",
            "reason": str(exc),
            "installed_models": [],
            "results": [],
        }

    try:
        commits = fetch_fn(repo, commits_count)
    except (subprocess.CalledProcessError, OSError, ValueError) as exc:
        return {
            **base,
            "status": "git_error",
            "reason": f"{type(exc).__name__}: {exc}",
            "installed_models": installed,
            "skipped_models": list(models),
            "results": [],
        }

    results: list[dict[str, Any]] = []
    skipped: list[str] = []
    for model in models:
        if model not in installed:
            skipped.append(model)
            continue
        results.append(
            measure_model(model, commits, timeout=timeout, generate_fn=generate_fn)
        )
    return {
        **base,
        "status": "ok" if results else "no_matching_models",
        "installed_models": installed,
        "skipped_models": skipped,
        "results": results,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scheduled zero-cost measurement of local Ollama draft models (D061)."
    )
    parser.add_argument(
        "--repo", type=Path, default=Path(__file__).resolve().parents[1]
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=list(DEFAULT_MODELS),
        help="Ollama model names to evaluate.",
    )
    parser.add_argument("--commits", type=int, default=DEFAULT_COMMITS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument(
        "--skip-if-unreachable",
        action="store_true",
        help="Exit 0 with status=ollama_unreachable when Ollama is not running.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.commits < 1:
        print("local_draft_measure: --commits must be positive", file=sys.stderr)
        return 1

    report = run_measurement(
        args.repo.resolve(),
        list(args.models),
        commits_count=args.commits,
        timeout=args.timeout,
        probe_fn=probe_ollama_models,
    )
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    status = report["status"]
    if status == "ollama_unreachable":
        print(f"local_draft_measure: ollama_unreachable ({report.get('reason', '')})")
        return 0 if args.skip_if_unreachable else ld.EXIT_UNREACHABLE
    if status == "git_error":
        print(
            f"local_draft_measure: git_error ({report.get('reason', '')})",
            file=sys.stderr,
        )
        return 1
    if status == "no_matching_models":
        print(
            "local_draft_measure: no_matching_models "
            f"(requested={report['requested_models']}, installed={report['installed_models']})"
        )
        return 0 if args.skip_if_unreachable else 1

    for row in report["results"]:
        print(
            f"{row['model']}: valid={row['valid']}/{row['commits']} "
            f"({row['acceptance_rate']:.1%}), first_try={row['first_try_valid']}/{row['commits']}, "
            f"median_lat={row['median_latency_s']}s"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
