"""Scheduled unattended harvest refresh (D012, D110).

Reads ``harvest-manifest.json``, ``harvest-ip-ledger.json``, and the latest
upstream proposals written by ``src.upstream_prepare``.

- Audits the ledger against Rule 9 of ``2026-09-13-t12-update-policy.md``
  (every ``pending`` IP must declare ``trigger_when``; closed IPs are counted
  in the summary and never mixed into open proposals).
- Evaluates upstream updates into deterministic Rule 9 proposals
  (``Deferred`` with ``trigger_when=["ci"]`` + ``advisor_gate`` until actually
  installed, or ``Skip`` with a closed reason for ``detenida``/``error``).
  Per Rule 9, ``Adapt`` is reserved for capabilities already distilled/installed
  and verified — never claimed before installation.
- With ``--sync-ledger`` (and not ``--dry-run``), idempotently opens new
  upstream proposals in ``harvest-ip-ledger.json`` and validates the ledger
  before writing.

Every installable proposal routes through the independent advisor gate
(``fail_open=false``, author != advisor) and mechanical D058/D092 guardrails —
never blocking on operator approval. Pure stdlib, deterministic, no network.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from src.harvest_ip_ledger import IP, TRIGGER_DOMAINS, load_ledger, validate_ledger
from src.harvest_manifest import Piece, load_manifest, piece_status

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = ROOT / "docs" / "healthchecks" / "harvest"
DEFAULT_UPSTREAMS_DIR = ROOT / "docs" / "healthchecks" / "upstreams"

PROPOSAL_VERDICTS = ("Deferred", "Skip", "Untriaged")


@dataclass(frozen=True)
class HarvestProposal:
    """Open harvest refresh proposal evaluated under Rules 8-9."""

    id: str
    source_kind: str  # "ledger_ip" | "upstream_piece"
    repo: str
    title: str
    verdict: str  # Deferred | Skip | Untriaged (Adapt only once installed)
    reason: str
    recommended_action: str = "none"  # "Adapt" | "none"
    trigger_when: tuple[str, ...] = ()
    gate: str = "none"  # "advisor_gate" | "none"
    operator_approval_required: bool = False
    harvest_note: str = ""


def classify_open_ip(
    item: IP,
    *,
    active_domains: frozenset[str] = frozenset(),
) -> HarvestProposal | None:
    """Classify an open ledger IP under Rule 9.

    Closed IPs (``implemented``, ``rejected``, ``superseded``) return ``None``
    so open proposals are never mixed with historical closures.
    """
    if item.status in ("implemented", "rejected", "superseded"):
        return None

    if item.status == "partial":
        return HarvestProposal(
            id=item.id,
            source_kind="ledger_ip",
            repo=item.repo,
            title=item.title,
            verdict="Deferred",
            recommended_action="Adapt",
            reason=(
                f"adopcion parcial ({', '.join(item.evidence)}): completar "
                "bajo advisor gate antes de cerrar como Adapt"
            ),
            gate="advisor_gate",
            harvest_note=item.harvest_note,
        )

    # status == "pending"
    if not item.trigger_when:
        return HarvestProposal(
            id=item.id,
            source_kind="ledger_ip",
            repo=item.repo,
            title=item.title,
            verdict="Untriaged",
            reason="pending IP sin trigger_when: requiere clasificacion (regla 9)",
            trigger_when=(),
            gate="none",
            harvest_note=item.harvest_note,
        )

    matched = sorted(set(item.trigger_when) & active_domains)
    if matched:
        return HarvestProposal(
            id=item.id,
            source_kind="ledger_ip",
            repo=item.repo,
            title=item.title,
            verdict="Deferred",
            recommended_action="Adapt",
            reason=(
                f"dominio activo ({', '.join(matched)}): candidato a Adapt "
                "(reglas 8-9); permanece Deferred hasta instalar skill/gate "
                "bajo advisor gate"
            ),
            trigger_when=item.trigger_when,
            gate="advisor_gate",
            harvest_note=item.harvest_note,
        )

    return HarvestProposal(
        id=item.id,
        source_kind="ledger_ip",
        repo=item.repo,
        title=item.title,
        verdict="Deferred",
        reason=(
            f"dormido hasta disparador ({', '.join(item.trigger_when)}) "
            "segun regla 9"
        ),
        trigger_when=item.trigger_when,
        gate="none",
        harvest_note=item.harvest_note,
    )


def _latest_upstream_json(upstreams_dir: Path) -> Path | None:
    if not upstreams_dir.is_dir():
        return None
    candidates = sorted(
        p for p in upstreams_dir.glob("*.json") if p.is_file() and p.stem != "applied"
    )
    return candidates[-1] if candidates else None


def classify_upstream_items(
    pieces: list[Piece],
    upstreams_dir: Path | None,
) -> list[HarvestProposal]:
    """Open refresh proposals from the latest upstream_prepare JSON if present."""
    if upstreams_dir is None:
        return []
    latest = _latest_upstream_json(upstreams_dir)
    if latest is None:
        return []
    try:
        payload = json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = payload.get("items")
    if not isinstance(items, list):
        return []

    note_ref = f"docs/healthchecks/upstreams/{latest.stem}.md"
    by_id = {p.id: p for p in pieces}
    proposals: list[HarvestProposal] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        item_id = str(raw.get("id") or "").strip()
        if not item_id:
            continue
        upstream_verdict = str(raw.get("verdict") or "").strip()
        if upstream_verdict in ("sin cambios", "ignorada", ""):
            continue
        piece = by_id.get(item_id)
        repo = str(raw.get("repo") or (piece.source.repo if piece else "") or "-")
        current = str(raw.get("current") or "-")
        latest_ver = str(raw.get("latest") or "-")
        title = f"Upstream {item_id}: {current} -> {latest_ver} ({upstream_verdict})"
        prop_id = f"refresh/{item_id}/{latest_ver}"

        if upstream_verdict == "lista":
            proposals.append(
                HarvestProposal(
                    id=prop_id,
                    source_kind="upstream_piece",
                    repo=repo,
                    title=title,
                    verdict="Deferred",
                    recommended_action="Adapt",
                    reason=(
                        "actualizacion lista: candidata a Adapt via "
                        "upstream_apply --auto-low-risk con backup, local_ci y "
                        "advisor gate (sin aprobacion del operador)"
                    ),
                    trigger_when=("ci",),
                    gate="advisor_gate",
                    harvest_note=note_ref,
                )
            )
        elif upstream_verdict == "revisar":
            proposals.append(
                HarvestProposal(
                    id=prop_id,
                    source_kind="upstream_piece",
                    repo=repo,
                    title=title,
                    verdict="Deferred",
                    recommended_action="Adapt",
                    reason=(
                        "actualizacion con banderas de riesgo: requiere revision "
                        "por advisor gate / council antes de aplicar"
                    ),
                    trigger_when=("ci",),
                    gate="advisor_gate",
                    harvest_note=note_ref,
                )
            )
        else:
            # detenida / error
            proposals.append(
                HarvestProposal(
                    id=prop_id,
                    source_kind="upstream_piece",
                    repo=repo,
                    title=title,
                    verdict="Skip",
                    reason=f"upstream {upstream_verdict}: no se aplica automaticamente",
                    gate="none",
                    harvest_note=note_ref,
                )
            )
    return proposals


def sync_proposals_to_ledger(
    ledger_path: Path,
    upstream_proposals: list[HarvestProposal],
) -> list[str]:
    """Idempotently append new upstream proposals to *ledger_path*.

    Returns the list of newly added proposal IDs. Validates the full ledger
    before writing so an invalid row can never reach disk.
    """
    if not upstream_proposals:
        return []
    raw_data = json.loads(ledger_path.read_text(encoding="utf-8"))
    raw_ips = raw_data.get("ips")
    if not isinstance(raw_ips, list):
        raise ValueError("ledger ips must be a list")
    existing_ids = {row.get("id") for row in raw_ips if isinstance(row, dict)}

    added: list[str] = []
    for prop in upstream_proposals:
        if prop.id in existing_ids:
            continue
        if prop.verdict == "Skip":
            row: dict[str, Any] = {
                "id": prop.id,
                "harvest_note": prop.harvest_note
                or "docs/healthchecks/upstreams/latest.md",
                "repo": prop.repo,
                "title": prop.title,
                "status": "rejected",
                "evidence": [],
                "notes": f"Skip (regla 9, refresh programado): {prop.reason}",
            }
        else:
            triggers = list(prop.trigger_when) if prop.trigger_when else ["ci"]
            row = {
                "id": prop.id,
                "harvest_note": prop.harvest_note
                or "docs/healthchecks/upstreams/latest.md",
                "repo": prop.repo,
                "title": prop.title,
                "status": "pending",
                "evidence": [],
                "notes": f"Deferred (regla 9, refresh programado): {prop.reason}",
                "trigger_when": triggers,
            }
        raw_ips.append(row)
        existing_ids.add(prop.id)
        added.append(prop.id)

    if added:
        validate_ledger(raw_data)
        ledger_path.write_text(
            json.dumps(raw_data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return added


def build_refresh_report(
    pieces: list[Piece],
    ips: list[IP],
    *,
    active_domains: frozenset[str] = frozenset(),
    upstreams_dir: Path | None = None,
    today: str | None = None,
    ledger_added_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Build the deterministic harvest refresh report."""
    known_ledger_ids = {ip.id for ip in ips}
    ip_proposals = [
        p
        for ip in ips
        if (p := classify_open_ip(ip, active_domains=active_domains)) is not None
    ]
    upstream_proposals = [
        p
        for p in classify_upstream_items(pieces, upstreams_dir)
        if p.id not in known_ledger_ids
    ]
    all_proposals = ip_proposals + upstream_proposals

    by_verdict = Counter(p.verdict for p in all_proposals)
    by_status = Counter(ip.status for ip in ips)
    untriaged = [p.id for p in ip_proposals if p.verdict == "Untriaged"]
    advisor_gated = [p.id for p in all_proposals if p.gate == "advisor_gate"]
    adapt_candidates = [p.id for p in all_proposals if p.recommended_action == "Adapt"]
    manifest_counts = Counter(piece_status(p) for p in pieces)

    return {
        "schema_version": "1",
        "date": today or date.today().isoformat(),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "policy": "2026-09-13-t12-update-policy.md (rules 8-9, D012/D110)",
        "install_gate": "advisor_gate (fail_open=false, author != advisor)",
        "operator_approval_required": False,
        "active_domains": sorted(active_domains),
        "manifest_summary": {
            "total": len(pieces),
            "by_status": dict(sorted(manifest_counts.items())),
        },
        "ledger_summary": {
            "total": len(ips),
            "closed_implemented": by_status.get("implemented", 0),
            "closed_rejected": by_status.get("rejected", 0),
            "closed_superseded": by_status.get("superseded", 0),
            "open_partial": by_status.get("partial", 0),
            "open_pending": by_status.get("pending", 0),
            "untriaged_pending": len(untriaged),
            "untriaged_ids": untriaged,
            "newly_opened_ids": list(ledger_added_ids or []),
        },
        "verdict_counts": {v: by_verdict.get(v, 0) for v in PROPOSAL_VERDICTS},
        "adapt_candidate_count": len(adapt_candidates),
        "advisor_gated_count": len(advisor_gated),
        "proposals": [asdict(p) for p in all_proposals],
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Render the refresh report as compact Markdown."""
    vc = report["verdict_counts"]
    ls = report["ledger_summary"]
    lines = [
        f"# Harvest refresh — {report['date']}",
        "",
        f"- Politica: `{report['policy']}`",
        f"- Gate de instalacion: `{report['install_gate']}`",
        f"- Manifest: {report['manifest_summary']['total']} piezas",
        f"- Ledger: {ls['total']} IPs "
        f"(cerrados: implemented={ls['closed_implemented']}, "
        f"rejected={ls['closed_rejected']}, superseded={ls['closed_superseded']}; "
        f"abiertos: partial={ls['open_partial']}, pending={ls['open_pending']}, "
        f"sin disparador={ls['untriaged_pending']})",
        f"- Propuestas abiertas (regla 9): Deferred={vc['Deferred']}, "
        f"Skip={vc['Skip']}, Untriaged={vc['Untriaged']} "
        f"(candidatas a Adapt bajo advisor gate: {report['adapt_candidate_count']})",
        f"- Propuestas nuevas registradas en el ledger: {len(ls['newly_opened_ids'])}",
        "",
    ]

    actionable = [
        p
        for p in report["proposals"]
        if p["verdict"] == "Untriaged" or p["gate"] == "advisor_gate"
    ]
    if actionable:
        lines.append("## Propuestas activas (advisor gate o sin clasificar)")
        lines.append("")
        lines.append("| ID | Origen | Veredicto | Accion | Gate | Motivo |")
        lines.append("|---|---|---|---|---|---|")
        for p in actionable:
            reason = str(p["reason"]).replace("|", "/")
            lines.append(
                f"| `{p['id']}` | {p['source_kind']} | {p['verdict']} | "
                f"{p['recommended_action']} | {p['gate']} | {reason} |"
            )
        lines.append("")
    else:
        lines.append("## Propuestas activas")
        lines.append("")
        lines.append("Sin propuestas pendientes de accion inmediata.")
        lines.append("")

    return "\n".join(lines)


def write_report(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    """Write ``<date>.json`` and ``<date>.md`` under *out_dir*."""
    out_dir.mkdir(parents=True, exist_ok=True)
    day = report["date"]
    json_path = out_dir / f"{day}.json"
    md_path = out_dir / f"{day}.md"
    json_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def _default_vault_paths() -> tuple[Path, Path]:
    from src._vault import DEFAULT_VAULT

    arch = DEFAULT_VAULT / "10_Specs" / "arquitectura"
    return arch / "harvest-manifest.json", arch / "harvest-ip-ledger.json"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Scheduled unattended harvest refresh (D012, Rules 8-9)."
    )
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--ledger", type=Path, default=None)
    parser.add_argument("--upstreams-dir", type=Path, default=DEFAULT_UPSTREAMS_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument(
        "--domain",
        action="append",
        choices=TRIGGER_DOMAINS,
        default=[],
        help="Mark a trigger domain active to flag matching dormant IPs as Adapt candidates.",
    )
    parser.add_argument(
        "--sync-ledger",
        action="store_true",
        help="Idempotently append new upstream refresh proposals to harvest-ip-ledger.json.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print summary without writing report files or mutating the ledger.",
    )
    parser.add_argument(
        "--fail-on-untriaged",
        action="store_true",
        help="Exit non-zero if any pending IP lacks trigger_when.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    default_manifest, default_ledger = _default_vault_paths()
    manifest_path = args.manifest or default_manifest
    ledger_path = args.ledger or default_ledger

    try:
        pieces = load_manifest(manifest_path)
        ips = load_ledger(ledger_path)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"INVALID harvest input: {exc}")
        return 1

    added_ids: list[str] = []
    if args.sync_ledger and not args.dry_run:
        upstream_props = classify_upstream_items(pieces, args.upstreams_dir)
        try:
            added_ids = sync_proposals_to_ledger(ledger_path, upstream_props)
            if added_ids:
                ips = load_ledger(ledger_path)
        except (ValueError, OSError, json.JSONDecodeError) as exc:
            print(f"INVALID ledger sync: {exc}")
            return 1

    report = build_refresh_report(
        pieces,
        ips,
        active_domains=frozenset(args.domain),
        upstreams_dir=args.upstreams_dir,
        ledger_added_ids=added_ids,
    )

    if not args.dry_run:
        json_path, md_path = write_report(report, args.out_dir)
        print(f"Wrote {json_path} and {md_path}")

    vc = report["verdict_counts"]
    untriaged = report["ledger_summary"]["untriaged_pending"]
    print(
        f"Harvest refresh ({report['date']}): "
        f"Deferred={vc['Deferred']}, Skip={vc['Skip']}, "
        f"Untriaged={vc['Untriaged']}, "
        f"adapt_candidates={report['adapt_candidate_count']}, "
        f"advisor_gated={report['advisor_gated_count']}, "
        f"ledger_added={len(added_ids)}"
    )
    if args.fail_on_untriaged and untriaged > 0:
        print(
            f"FAIL: {untriaged} pending IP(s) lack trigger_when: "
            + ", ".join(report["ledger_summary"]["untriaged_ids"])
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
