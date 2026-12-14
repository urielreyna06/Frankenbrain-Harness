"""Registry of temporary API-key leases, metadata only, never values.

Harvest openbao IP-3. The operator rule: a temporary API key lives only as a
process environment variable, never in a file. The registry therefore stores
what is needed to remember to revoke it -- the variable *name*, when it was
created, when it expires, where it was used -- and nothing that could be the
key. Entries are checked with ``secrets_gate.scan_text`` before every write.

The file lives in the state directory (``FBK_STATE_DIR`` or
``~/.local/state/frankenbrain``), not in the repo or the vault.

    python -m src.key_leases add OPENAI_API_KEY --ttl-hours 4 --used-in "lane X"
    python -m src.key_leases list
    python -m src.key_leases revoke OPENAI_API_KEY
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from src.learning_capture import state_dir
from src.secrets_gate import scan_text

REGISTRY_NAME = "key-leases.json"
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def registry_path() -> Path:
    return state_dir() / REGISTRY_NAME


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value, _STAMP).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def read_leases(path: Path | None = None) -> list[dict[str, Any]]:
    """All entries; a missing or malformed registry reads as empty."""
    target = path or registry_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict)]


def _write(leases: list[dict[str, Any]], path: Path) -> None:
    text = json.dumps(leases, indent=2, ensure_ascii=False) + "\n"
    # Scan the raw values too: JSON escaping (\") hides quoted secrets from the gate.
    raw = "\n".join(str(v) for e in leases for v in e.values())
    if scan_text(text, str(path)) or scan_text(raw, str(path)):
        raise ValueError("lease registry would contain something that looks like a key")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def add_lease(
    name: str,
    ttl: timedelta,
    used_in: str = "",
    *,
    now: datetime | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    """Record a lease for env var *name*; raises ValueError on a non-name or a key."""
    if not _ENV_NAME.match(name):
        raise ValueError(f"not an environment variable name: {name!r}")
    created = now or _now()
    entry = {
        "name": name,
        "created": created.strftime(_STAMP),
        "expires": (created + ttl).strftime(_STAMP),
        "used_in": used_in,
        "revoked": False,
    }
    target = path or registry_path()
    leases = [e for e in read_leases(target) if e.get("name") != name]
    leases.append(entry)
    _write(leases, target)
    return entry


def revoke_lease(name: str, path: Path | None = None) -> bool:
    target = path or registry_path()
    leases = read_leases(target)
    found = False
    for entry in leases:
        if entry.get("name") == name and not entry.get("revoked"):
            entry["revoked"] = True
            found = True
    if found:
        _write(leases, target)
    return found


def expired_leases(
    now: datetime | None = None, path: Path | None = None
) -> list[dict[str, Any]]:
    """Unrevoked leases whose expiry has passed (unparseable expiry counts)."""
    moment = now or _now()
    out = []
    for entry in read_leases(path):
        if entry.get("revoked"):
            continue
        expires = _parse(entry.get("expires"))
        if expires is None or expires <= moment:
            out.append(entry)
    return out


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.key_leases", description=__doc__.split("\n")[0]
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add", help="record a lease (name only, never the value)")
    add.add_argument("name")
    add.add_argument("--ttl-hours", type=float, required=True)
    add.add_argument("--used-in", default="")
    revoke = sub.add_parser("revoke", help="mark a lease revoked at the provider")
    revoke.add_argument("name")
    sub.add_parser("list", help="show all leases")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.cmd == "add":
        try:
            add_lease(args.name, timedelta(hours=args.ttl_hours), args.used_in)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        return 0
    if args.cmd == "revoke":
        if not revoke_lease(args.name):
            print(f"no active lease: {args.name}", file=sys.stderr)
            return 1
        return 0
    expired = {e.get("name") for e in expired_leases()}
    for entry in read_leases():
        state = (
            "revoked"
            if entry.get("revoked")
            else "EXPIRED" if entry.get("name") in expired else "active"
        )
        print(
            f"{entry.get('name')}  {state}  created {entry.get('created')}  "
            f"expires {entry.get('expires')}  used in: {entry.get('used_in') or '-'}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
