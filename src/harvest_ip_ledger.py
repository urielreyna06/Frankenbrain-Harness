"""Validate and summarise the harvest improvement-point (IP) ledger.

The ledger (vault ``10_Specs/arquitectura/harvest-ip-ledger.json``) records
every proposal from the harvest notes and what became of it. Pure stdlib.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = "1"
STATUSES = ("implemented", "partial", "pending", "rejected", "superseded")
TRIGGER_DOMAINS = ("frontend", "auth", "pdf", "db", "browser", "ci", "api")
_REQUIRED = ("id", "harvest_note", "repo", "title", "status", "evidence", "notes")
# These two claim work was done, so they must point at something concrete.
_NEEDS_EVIDENCE = ("implemented", "partial")
# Only unstarted/deferred IPs can wait on a domain trigger.
_TRIGGER_ALLOWED_STATUSES = ("pending",)


@dataclass(frozen=True)
class IP:
    id: str
    harvest_note: str
    repo: str
    title: str
    status: str
    evidence: tuple[str, ...]
    notes: str
    trigger_when: tuple[str, ...] = ()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _parse_ip(raw: object, index: int) -> IP:
    _require(isinstance(raw, dict), f"ips[{index}] must be an object")
    assert isinstance(raw, dict)
    for key in _REQUIRED:
        _require(key in raw, f"ips[{index}] missing {key!r}")
    for key in ("id", "harvest_note", "repo", "title", "status"):
        _require(
            isinstance(raw[key], str) and raw[key].strip(),
            f"ips[{index}].{key} must be a non-empty string",
        )
    _require(isinstance(raw["notes"], str), f"ips[{index}].notes must be a string")
    evidence = raw["evidence"]
    _require(
        isinstance(evidence, list)
        and all(isinstance(item, str) and item.strip() for item in evidence),
        f"ips[{index}].evidence must be a list of non-empty strings",
    )
    label = raw["id"]
    _require(
        raw["status"] in STATUSES,
        f"{label}: status {raw['status']!r} not in {', '.join(STATUSES)}",
    )
    _require(
        raw["status"] not in _NEEDS_EVIDENCE or bool(evidence),
        f"{label}: status {raw['status']!r} requires at least one evidence entry",
    )
    trigger_when: tuple[str, ...] = ()
    if "trigger_when" in raw:
        raw_trigger = raw["trigger_when"]
        _require(
            raw["status"] in _TRIGGER_ALLOWED_STATUSES,
            f"{label}: trigger_when is only allowed when status is "
            f"{', '.join(_TRIGGER_ALLOWED_STATUSES)} (got {raw['status']!r})",
        )
        _require(
            isinstance(raw_trigger, list) and len(raw_trigger) > 0,
            f"{label}: trigger_when must be a non-empty list",
        )
        assert isinstance(raw_trigger, list)
        for domain in raw_trigger:
            _require(
                isinstance(domain, str) and domain in TRIGGER_DOMAINS,
                f"{label}: unknown trigger_when domain {domain!r} "
                f"(expected one of {', '.join(TRIGGER_DOMAINS)})",
            )
        trigger_when = tuple(raw_trigger)
    return IP(
        id=raw["id"],
        harvest_note=raw["harvest_note"],
        repo=raw["repo"],
        title=raw["title"],
        status=raw["status"],
        evidence=tuple(evidence),
        notes=raw["notes"],
        trigger_when=trigger_when,
    )


def validate_ledger(data: object) -> list[IP]:
    """Validate *data* and return the parsed IPs. Raises ValueError."""
    _require(isinstance(data, dict), "ledger must be a JSON object")
    assert isinstance(data, dict)
    _require(
        data.get("schema_version") == SCHEMA_VERSION,
        f"schema_version must be {SCHEMA_VERSION!r}",
    )
    raw_ips = data.get("ips")
    _require(isinstance(raw_ips, list), "ips must be a list")
    assert isinstance(raw_ips, list)
    ips = [_parse_ip(raw, index) for index, raw in enumerate(raw_ips)]
    seen: set[str] = set()
    for item in ips:
        _require(item.id not in seen, f"duplicate id {item.id!r}")
        seen.add(item.id)
    return ips


def load_ledger(path: Path) -> list[IP]:
    """Load and validate the ledger at *path*."""
    return validate_ledger(json.loads(path.read_text(encoding="utf-8")))


def dormant_ips(ledger: Sequence[IP] | dict, domain: str) -> list[IP]:
    """Return dormant (pending) IPs whose ``trigger_when`` includes *domain*."""
    _require(
        isinstance(domain, str) and domain in TRIGGER_DOMAINS,
        f"unknown trigger domain {domain!r}; expected one of {', '.join(TRIGGER_DOMAINS)}",
    )
    ips: Sequence[IP] = validate_ledger(ledger) if isinstance(ledger, dict) else ledger
    return [
        item
        for item in ips
        if item.status in _TRIGGER_ALLOWED_STATUSES and domain in item.trigger_when
    ]


def summarize(ips: list[IP]) -> dict:
    """Counts by status and by repo (with a per-status breakdown)."""
    by_status = {status: 0 for status in STATUSES}
    by_repo: dict[str, dict[str, int]] = {}
    for item in ips:
        by_status[item.status] += 1
        repo = by_repo.setdefault(item.repo, {status: 0 for status in STATUSES})
        repo[item.status] += 1
    return {
        "total": len(ips),
        "by_status": by_status,
        "by_repo": dict(sorted(by_repo.items())),
    }


def _default_path() -> Path:
    from src._vault import DEFAULT_VAULT

    return DEFAULT_VAULT / "10_Specs" / "arquitectura" / "harvest-ip-ledger.json"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate and report the harvest IP ledger."
    )
    parser.add_argument(
        "--ledger",
        type=Path,
        default=None,
        help="Path to harvest-ip-ledger.json (default: vault "
        "10_Specs/arquitectura/harvest-ip-ledger.json).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if the ledger is invalid (summary only otherwise).",
    )
    parser.add_argument(
        "--trigger",
        choices=TRIGGER_DOMAINS,
        default=None,
        help="List dormant IPs triggered by the given domain and exit 0.",
    )
    parser.add_argument(
        "--require-triggers",
        action="store_true",
        help="Exit non-zero if any pending IP lacks trigger_when (Rule 9).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    path = args.ledger if args.ledger is not None else _default_path()
    try:
        ips = load_ledger(path)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"INVALID ledger {path}: {exc}")
        return 1

    if args.trigger is not None:
        matches = dormant_ips(ips, args.trigger)
        if not matches:
            print(f"Harvest IPs dormidos para {args.trigger}: ninguno")
            return 0
        print(f"Harvest IPs dormidos para {args.trigger} ({len(matches)}):")
        for item in matches:
            print(f"  - {item.id} ({item.repo}): {item.title}")
        return 0

    summary = summarize(ips)
    if not args.check:
        for item in ips:
            print(f"{item.id:62} {item.status:12} {item.repo}")
    print(
        f"{summary['total']} IP(s): "
        + ", ".join(f"{k}={v}" for k, v in summary["by_status"].items())
    )
    for repo, counts in summary["by_repo"].items():
        detail = ", ".join(f"{k}={v}" for k, v in counts.items() if v)
        print(f"  {repo}: {detail}")
    if args.require_triggers:
        missing = [
            item.id
            for item in ips
            if item.status in _TRIGGER_ALLOWED_STATUSES and not item.trigger_when
        ]
        if missing:
            print(
                f"INVALID ledger {path}: {len(missing)} pending IP(s) without "
                f"trigger_when: {', '.join(missing)}"
            )
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
