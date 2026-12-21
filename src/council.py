"""Unattended, auditable three-voice council."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any, Callable

from src.delegate_budget import Budget
from src.delegate_dispatch import (
    DelegationTask,
    _ROUTE_RE,
    build_command,
    dispatch,
    spawn,
)
from src.delegate_fallback import FallbackPolicy
from src.learning_capture import state_dir as default_state_dir
from src.quota_status import build_report
from src.secrets_gate import scan_text

ROLES = ("Skeptic", "Pragmatist", "Critic")
PROVIDERS = ("claude", "codex", "agy", "muse")
DEFAULT_ROUTES_CONFIG = (
    Path(__file__).resolve().parents[1] / "config/council-routes.json"
)
UNQUOTED_SECRET = re.compile(
    r"(?i)\b(?:api[_-]?key|secret|token|password|passwd|passphrase)\s*[:=]\s*[^\s\"']{12,}"
)
LEVEL_BUDGETS = {"moderado": 8000, "complejo": 15000, "critico": 25000}
RAW_LIMIT = 16384
SCHEMA = (
    "Return only a JSON object with keys role, position, risks, recommendation, "
    "confidence, safety_veto, veto_option. Position is an option id or reject; "
    "risks is a list of strings; confidence is between 0 and 1; safety_veto "
    "is a boolean; veto_option is an option id or empty."
)


def provider(route: str) -> str:
    return route.partition(":")[0]


def load_routes(path: Path = DEFAULT_ROUTES_CONFIG) -> dict[str, str]:
    routes = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(routes, dict) or set(routes) != set(PROVIDERS):
        raise ValueError("routes config must contain exactly claude, codex, agy, muse")
    for name, route in routes.items():
        if (
            not isinstance(route, str)
            or not _ROUTE_RE.fullmatch(route)
            or provider(route) != name
        ):
            raise ValueError(f"invalid route for {name}: {route}")
        try:
            build_command(
                DelegationTask("validation", "prompt", ".", ".", name, route), "."
            )
        except ValueError as error:
            raise ValueError(f"invalid route for {name}: {route}") from error
    return routes


def select_routes(
    report: dict[str, Any], author: str, route_map: dict[str, str] | None = None
) -> list[str]:
    route_map = route_map if route_map is not None else load_routes()
    statuses = {row["agent"]: row["status"] for row in report["agents"]}
    names = [
        name
        for name in report["recommended_order"]
        if name != author and statuses.get(name) in ("AVAILABLE", "NO_DATA")
    ]
    names = [name for name in names if statuses[name] == "AVAILABLE"] + [
        name for name in names if statuses[name] == "NO_DATA"
    ]
    # Antigravity availability is a local estimate, used only as a fallback.
    agy = report.get("antigravity_local", {})
    if (
        author != "agy"
        and agy.get("brain_dir_found")
        and agy.get("conversations_7d", 0) > 0
        and agy.get("quota_errors_today", 0) == 0
    ):
        first_no_data = next(
            (i for i, name in enumerate(names) if statuses[name] == "NO_DATA"),
            len(names),
        )
        names.insert(first_no_data, "agy")
    names = list(dict.fromkeys(name for name in names if name in route_map))
    if len(names) < 2:
        return []
    # With two usable providers, the third voice reuses one provider.
    return [route_map[name] for name in (names + names[:1])[:3]]


def parse_vote(raw: str | None, role: str, route: str) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    decoder = json.JSONDecoder()
    vote = None
    for match in re.finditer(r"\{", raw):
        try:
            vote, _ = decoder.raw_decode(raw[match.start() :])
            break
        except ValueError:
            continue
    if vote is None:
        return None
    if not isinstance(vote, dict) or vote.get("role") != role:
        return None
    if not isinstance(vote.get("position"), str) or not vote["position"].strip():
        return None
    if not isinstance(vote.get("risks"), list) or not all(
        isinstance(risk, str) for risk in vote["risks"]
    ):
        return None
    if not isinstance(vote.get("recommendation"), str):
        return None
    confidence = vote.get("confidence")
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not 0 <= confidence <= 1
    ):
        return None
    if not isinstance(vote.get("safety_veto"), bool):
        return None
    if not isinstance(vote.get("veto_option", ""), str):
        return None
    if vote["safety_veto"] and not vote.get("veto_option"):
        return None
    known = ("role", "position", "risks", "recommendation", "confidence")
    known += ("safety_veto", "veto_option")
    return {**{key: vote[key] for key in known if key in vote}, "route": route}


def synthesize(votes: list[dict[str, Any]], brief: str) -> tuple[str | None, str]:
    if len(votes) < 2 or len({provider(v["route"]) for v in votes}) < 2:
        return None, "no quorum"
    vetoed = {v["veto_option"] for v in votes if v["safety_veto"]}
    counts = Counter(v["position"] for v in votes if v["position"] != "reject")
    winners = [option for option, count in counts.items() if count >= 2]
    if winners:
        return (
            (None, "majority vetoed")
            if winners[0] in vetoed
            else (winners[0], "majority")
        )
    default = re.search(r"(?im)^Reversible default:\s*(\S.*?)\s*$", brief)
    if default and default.group(1) not in vetoed:
        return default.group(1), "reversible default"
    return None, "split quorum or all options vetoed"


def render_entry(
    brief: str,
    digest: str,
    results: list[dict[str, Any]],
    winner: str | None,
    reason: str,
) -> str:
    def clean(value: object) -> str:
        return re.sub(r"\s+", " ", str(value).replace("**", " ")).strip()

    title_match = re.search(r"(?m)^# (.+)$", brief)
    title = clean(title_match.group(1)) if title_match else "Untitled"
    supporters = [
        r["vote"] for r in results if r["vote"] and r["vote"]["position"] == winner
    ]
    recommendation = (
        max(supporters, key=lambda v: v["confidence"])["recommendation"]
        if supporters
        else ""
    )
    voices = []
    for result in results:
        vote = result["vote"]
        details = (
            f"{clean(vote['position'])}, conf {vote['confidence']}"
            if vote
            else f"{clean(result['status'])}, {clean(result['reason'])}, conf -"
        )
        if vote and vote["safety_veto"]:
            details += f", veto {clean(vote['veto_option'])}"
        voices.append(f"{clean(result['role'])}=`{clean(result['route'])}` ({details})")
    status = (
        "Accepted (council)"
        if winner
        else (
            "Blocked (council unavailable)"
            if reason == "no providers"
            else f"Blocked (council: {reason})"
        )
    )
    decided = f"{clean(winner)} — {clean(recommendation)}" if winner else clean(reason)
    return (
        f"### {date.today().isoformat()} — Council: {title}\n"
        f"**Decided:** {decided}\n"
        f"**Origen:** council desatendido. Brief sha256: `{digest[:16]}`. Voces: {'; '.join(voices)}\n"
        f"Status: {status}"
    )


def run_council(
    brief_bytes: bytes,
    level: str,
    author: str,
    state_dir: Path,
    *,
    routes: list[str] | None = None,
    timeout: int = 240,
    budget: int | None = None,
    dry_run: bool = False,
    quota_report: dict[str, Any] | None = None,
    routes_config: Path = DEFAULT_ROUTES_CONFIG,
    # spawn, not subprocess.run: CreateProcess ignores PATHEXT, so codex.CMD
    # and muse.CMD only launch through the dispatcher's resolver (live smoke
    # 2026-12-21 failed with spawn_error under subprocess.run).
    run: Callable[..., Any] = spawn,
    result_sink: dict[str, Any] | None = None,
) -> tuple[int, str]:
    route_map = load_routes(routes_config)
    if (
        level not in LEVEL_BUDGETS
        or author not in route_map
        or timeout < 1
        or (budget is not None and budget < 1)
    ):
        raise ValueError("invalid level, author, timeout or budget")
    if routes is not None and (
        len(routes) != 3
        or any(
            not isinstance(r, str)
            or provider(r) == author
            or provider(r) not in route_map
            or not _ROUTE_RE.fullmatch(r)
            for r in routes
        )
    ):
        raise ValueError("routes must contain three valid non-author routes")
    brief = brief_bytes.decode("utf-8-sig")
    digest = hashlib.sha256(brief_bytes).hexdigest()
    if scan_text(brief, "brief"):
        return 2, "Status: Blocked (council: brief contains a secret)"
    selected = (
        routes
        if routes is not None
        else select_routes(quota_report or build_report(), author, route_map)
    )
    if selected and len({provider(route) for route in selected}) < 2:
        raise ValueError("routes require at least two providers")
    scratch = state_dir / "council" / digest
    results: list[dict[str, Any]] = []
    if selected and not dry_run:
        scratch.mkdir(parents=True, exist_ok=True)
        # `codex exec` refuses a non-git cwd ("Not inside a trusted directory");
        # an empty repo keeps the voice isolated without --skip-git-repo-check.
        if not (scratch / ".git").exists():
            run(
                ["git", "init", "-q", str(scratch)],
                check=False,
                capture_output=True,
                timeout=60,
            )
        for role, route in zip(ROLES, selected):
            # Prompt newlines are safe for agy.EXE; Muse cmd shims use --prompt-file in dispatch.
            prompt = f"{brief}\n\nRole: {role}. Do not write files.\n{SCHEMA}"
            task = DelegationTask(
                f"council-{digest[:16]}-{role}",
                prompt,
                str(scratch),
                str(scratch),
                provider(route),
                route,
            )
            raw: str | None = None
            status = "failed"
            failure_reason = "no output"
            try:
                response = dispatch(
                    task,
                    allowlist=[str(scratch)],
                    run=run,
                    policy=FallbackPolicy(max_attempts=2),
                    budget=Budget(budget or LEVEL_BUDGETS[level]),
                    log_path=state_dir / "council" / f"{digest}-dispatch.jsonl",
                    timeout_s=timeout,
                )
                status = response.status
                failure_reason = getattr(response, "reason", "")
                raw = response.output if response.status == "ok" else None
            except Exception as exc:
                # One failed voice cannot abort the remaining voices.
                failure_reason = repr(exc)
            results.append(
                {
                    "role": role,
                    "route": route,
                    "status": status,
                    "reason": redact_secrets(failure_reason),
                    "raw": redact_secrets(raw[:RAW_LIMIT]) if raw else None,
                    "vote": redact_vote(parse_vote(raw, role, route)),
                }
            )
    votes = [result["vote"] for result in results if result["vote"]]
    winner, reason = (
        synthesize(votes, brief)
        if selected and not dry_run
        else (None, "no providers" if not selected else "dry run")
    )
    if result_sink is not None:
        result_sink["winner"] = winner
    if dry_run:
        pairs = "; ".join(f"{role}=`{route}`" for role, route in zip(ROLES, selected))
        return 0, f"Voces: {pairs}\nStatus: DRY-RUN (not for decision-log)"
    entry = render_entry(brief, digest, results, winner, reason)
    if contains_secret(entry):
        return 2, "Status: Blocked (council: rendered entry contains a secret)"
    audit = {
        "brief_sha256": digest,
        "brief": brief,
        "routes": selected,
        "results": results,
        "votes": votes,
        "winner": winner,
        "reason": reason,
    }
    audit_path = state_dir / "council" / f"{digest}.jsonl"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(audit, ensure_ascii=False) + "\n")
    return (0 if winner else 3), entry


def contains_secret(value: str) -> bool:
    return bool(scan_text(value, "council") or UNQUOTED_SECRET.search(value))


def redact_vote(vote: dict[str, Any] | None) -> dict[str, Any] | None:
    if vote is None:
        return None
    return {
        **vote,
        **{
            field: redact_secrets(vote[field])
            for field in ("position", "recommendation", "veto_option")
        },
        "risks": [redact_secrets(risk) for risk in vote["risks"]],
    }


def redact_secrets(value: str) -> str:
    return "\n".join(
        "[REDACTED]" if contains_secret(line) else line for line in value.split("\n")
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brief-file", type=Path, required=True)
    parser.add_argument("--level", choices=LEVEL_BUDGETS, required=True)
    parser.add_argument("--author", choices=PROVIDERS, required=True)
    parser.add_argument("--routes-config", type=Path, default=DEFAULT_ROUTES_CONFIG)
    parser.add_argument("--routes")
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--budget", type=int)
    parser.add_argument("--state-dir", type=Path, default=default_state_dir())
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result: dict[str, Any] = {}
    try:
        code, entry = run_council(
            args.brief_file.read_bytes(),
            args.level,
            args.author,
            args.state_dir,
            routes=args.routes.split(",") if args.routes else None,
            timeout=args.timeout,
            budget=args.budget,
            dry_run=args.dry_run,
            routes_config=args.routes_config,
            result_sink=result,
        )
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(str(error))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.json:
        winner = result.get("winner") if code == 0 else None
        print(
            json.dumps(
                {
                    "status": "accepted" if winner is not None else "blocked",
                    "winner": winner,
                    "entry": entry,
                    "brief_sha256": hashlib.sha256(
                        args.brief_file.read_bytes()
                    ).hexdigest(),
                },
                ensure_ascii=False,
            )
        )
    else:
        print(entry)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
