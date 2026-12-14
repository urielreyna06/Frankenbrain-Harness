"""Structured source/harvest manifest for externally adopted components.

T12 (H06/TD06): every piece records its provenance -- pin, license, base and
local path -- or declares an explicit PROVENANCE GAP instead of inventing a
revision. Three-way diff is only allowed when the base is known (base_path and
base_commit present and the piece is not a gap); updates are manual by policy.

The manifest is the machine-readable companion to the narrative inventory
``00_Frankenbrain/06_HARVEST.md`` and the capability catalog (T11).
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = "1"

KINDS = frozenset(
    {
        "skill",
        "agent",
        "plugin",
        "runtime",
        "model",
        "tooling",
        "pattern",
        "reference",
    }
)

#: Harvest-flow verdicts allowed in a piece's optional ``verdict`` field. A
#: ``null`` verdict is valid only with a ``verdict_note`` (no evidence).
VERDICTS = frozenset({"Integrate", "Adapt", "Reference", "Skip"})

#: Kinds that are installed into the environment; patterns and references are
#: audited/harvested but never installed, so they carry no pin or local path.
INSTALLED_KINDS = KINDS - {"pattern", "reference"}


@dataclass(frozen=True)
class Source:
    repo: str | None
    pin: str | None
    license: str | None


@dataclass(frozen=True)
class Harvest:
    local_path: str | None
    base_path: str | None
    base_commit: str | None
    adopted: str | None
    status: str


@dataclass(frozen=True)
class Piece:
    id: str
    kind: str
    source: Source
    harvest: Harvest
    provenance_gap: bool
    gap_reason: str | None = None

    @property
    def can_three_way_diff(self) -> bool:
        """Three-way diff is only safe when the upstream base is known and the
        piece is actually installed (patterns and references are not)."""
        return (
            not self.provenance_gap
            and self.kind not in ("pattern", "reference")
            and bool(self.harvest.base_path)
            and bool(self.harvest.base_commit)
        )


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _parse_source(raw: dict) -> Source:
    return Source(
        repo=raw.get("repo"),
        pin=raw.get("pin"),
        license=raw.get("license"),
    )


def _parse_harvest(raw: dict) -> Harvest:
    return Harvest(
        local_path=raw.get("local_path"),
        base_path=raw.get("base_path"),
        base_commit=raw.get("base_commit"),
        adopted=raw.get("adopted"),
        status=raw.get("status", "pinned"),
    )


def _parse_piece(raw: dict) -> Piece:
    _require(isinstance(raw.get("id"), str) and raw["id"], "piece.id is required")
    _require(raw.get("kind") in KINDS, f"piece.kind must be one of {sorted(KINDS)}")
    if "verdict" in raw:
        if raw["verdict"] is None:
            _require(
                isinstance(raw.get("verdict_note"), str) and raw["verdict_note"],
                f"piece {raw['id']!r} has a null verdict without verdict_note",
            )
        else:
            _require(
                raw["verdict"] in VERDICTS,
                f"piece {raw['id']!r} verdict must be one of {sorted(VERDICTS)} or null",
            )
            _require(
                isinstance(raw.get("verdict_source"), str) and raw["verdict_source"],
                f"piece {raw['id']!r} has a verdict without verdict_source",
            )
    provenance_gap = bool(raw.get("provenance_gap"))
    if provenance_gap:
        _require(
            isinstance(raw.get("gap_reason"), str) and raw["gap_reason"],
            "provenance_gap pieces must declare a gap_reason",
        )
    else:
        source = raw.get("source", {})
        harvest = raw.get("harvest", {})
        if raw["kind"] in INSTALLED_KINDS:
            _require(
                isinstance(source.get("pin"), str) and source["pin"],
                f"piece {raw.get('id')!r} is not a gap but has no source.pin",
            )
            _require(
                isinstance(harvest.get("local_path"), str) and harvest["local_path"],
                f"piece {raw.get('id')!r} is not a gap but has no harvest.local_path",
            )
    return Piece(
        id=raw["id"],
        kind=raw["kind"],
        source=_parse_source(raw.get("source", {})),
        harvest=_parse_harvest(raw.get("harvest", {})),
        provenance_gap=provenance_gap,
        gap_reason=raw.get("gap_reason"),
    )


def validate_manifest(data: dict) -> list[Piece]:
    """Validate *data* and return the parsed pieces. Raises ValueError."""
    _require(
        data.get("schema_version") == SCHEMA_VERSION,
        f"schema_version must be {SCHEMA_VERSION!r}",
    )
    raw_pieces = data.get("pieces")
    _require(isinstance(raw_pieces, list), "pieces must be a list")
    return [_parse_piece(raw) for raw in raw_pieces]


def load_manifest(path: Path) -> list[Piece]:
    """Load and validate the manifest at *path*."""
    return validate_manifest(json.loads(path.read_text(encoding="utf-8")))


def piece_status(piece: Piece) -> str:
    """Derived status: PINNED, PROVENANCE_GAP or NOT_INSTALLED."""
    if piece.provenance_gap:
        return "PROVENANCE_GAP"
    if piece.kind in ("pattern", "reference"):
        return "NOT_INSTALLED"
    return "PINNED"


def report(pieces: list[Piece]) -> dict:
    """Summary counts for a manifest."""
    by_status: dict[str, int] = {}
    for piece in pieces:
        status = piece_status(piece)
        by_status[status] = by_status.get(status, 0) + 1
    return {
        "total": len(pieces),
        "by_status": by_status,
        "three_way_diff_eligible": sum(1 for p in pieces if p.can_three_way_diff),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate and report the source/harvest manifest."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Path to harvest-manifest.json (default: vault "
        "10_Specs/arquitectura/harvest-manifest.json).",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if the manifest is invalid.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.manifest is not None:
        path = args.manifest
    else:
        from src._vault import DEFAULT_VAULT

        path = DEFAULT_VAULT / "10_Specs" / "arquitectura" / "harvest-manifest.json"

    try:
        pieces = load_manifest(path)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"INVALID manifest {path}: {exc}")
        return 1

    summary = report(pieces)
    for piece in pieces:
        status = piece_status(piece)
        base = (
            f"base={piece.harvest.base_path}@{piece.harvest.base_commit}"
            if piece.can_three_way_diff
            else "no-base"
        )
        print(
            f"{piece.id:28} {piece.kind:9} {status:15} "
            f"pin={piece.source.pin or '-'} license={piece.source.license or '-'} "
            f"local={piece.harvest.local_path or '-'} {base}"
        )
    print(
        f"{summary['total']} piece(s): "
        + ", ".join(f"{k}={v}" for k, v in sorted(summary["by_status"].items()))
        + f"; three-way diff eligible: {summary['three_way_diff_eligible']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
