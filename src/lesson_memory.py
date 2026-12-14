"""Manual lesson memory (T18 / TD15): Observation → Hypothesis → Lesson.

The audit (M07) found capture, discovery and learning do not form one chain.
This module is the chain: each record points at its parent, raw observations
are never mutated, and a Core Rule is created only by an explicit operator
decision recorded on the record. Frequency of use and model self-assessment
never promote anything.

Progression (from the 2026-09-12 audit, §14):

    Observation → Hypothesis → Lesson → Validated Lesson → Pattern
    → Rule Candidate → Core Rule

A skipped stage is a ``PromotionError``. Discarding or superseding a record
returns a new store; the previous object is unchanged.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = "1"

STAGES = (
    "observation",
    "hypothesis",
    "lesson",
    "validated_lesson",
    "pattern",
    "rule_candidate",
    "core_rule",
)

STATUSES = ("active", "discarded", "superseded")

FRESHNESS_TIERS = ("pinned", "aging", "perishable")

AUTO_MAX_STAGE = "rule_candidate"

_NEXT = {STAGES[i]: STAGES[i + 1] for i in range(len(STAGES) - 1)}
_LESSON_MIN_INDEX = STAGES.index("lesson")
_AUTO_MAX_INDEX = STAGES.index(AUTO_MAX_STAGE)


class PromotionError(ValueError):
    """A promotion that skips a stage, or a Core Rule without an operator."""


@dataclass(frozen=True)
class Record:
    id: str
    stage: str
    status: str
    parent_id: str | None
    source: str
    timestamp: str
    task_type: str
    actor: str
    capability: str
    evidence_refs: tuple[str, ...]
    body: str
    operator_decision: str | None = None
    freshness_tier: str | None = None
    last_verified: str | None = None


@dataclass(frozen=True)
class Store:
    schema_version: str
    records: tuple[Record, ...] = ()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _record_from_dict(raw: dict) -> Record:
    _require(isinstance(raw, dict), "each record must be an object")
    _require(isinstance(raw.get("id"), str) and raw["id"], "record.id is required")
    stage = raw.get("stage")
    _require(stage in STAGES, f"record stage must be one of {STAGES}")
    status = raw.get("status", "active")
    _require(status in STATUSES, f"record status must be one of {STATUSES}")
    parent = raw.get("parent_id")
    if parent is not None:
        _require(isinstance(parent, str) and parent, "parent_id must be a string")
    refs = raw.get("evidence_refs") or []
    _require(isinstance(refs, list), "evidence_refs must be a list")
    freshness_tier = raw.get("freshness_tier")
    if freshness_tier is not None:
        _require(
            freshness_tier in FRESHNESS_TIERS,
            f"freshness_tier must be one of {FRESHNESS_TIERS}",
        )
    last_verified = raw.get("last_verified")
    if last_verified is not None:
        _require(
            isinstance(last_verified, str) and bool(last_verified.strip()),
            "last_verified must be a non-empty string",
        )
    return Record(
        id=raw["id"],
        stage=stage,
        status=status,
        parent_id=parent,
        source=str(raw.get("source", "")),
        timestamp=str(raw.get("timestamp", "")),
        task_type=str(raw.get("task_type", "")),
        actor=str(raw.get("actor", "")),
        capability=str(raw.get("capability", "")),
        evidence_refs=tuple(str(r) for r in refs),
        body=str(raw.get("body", "")),
        operator_decision=raw.get("operator_decision"),
        freshness_tier=freshness_tier,
        last_verified=last_verified,
    )


def _store_from_dict(data: dict) -> Store:
    _require(data.get("schema_version") == SCHEMA_VERSION, "schema_version must be '1'")
    raw_records = data.get("records")
    _require(isinstance(raw_records, list), "records must be a list")
    return Store(
        schema_version=data["schema_version"],
        records=tuple(_record_from_dict(raw) for raw in raw_records),
    )


def load_store(path: Path) -> Store:
    """Read the store. A missing or unreadable file is an empty store."""
    if not Path(path).is_file():
        return Store(schema_version=SCHEMA_VERSION)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Store(schema_version=SCHEMA_VERSION)
    if not isinstance(data, dict):
        return Store(schema_version=SCHEMA_VERSION)
    return _store_from_dict(data)


def validate_store(store: Store) -> None:
    """Every non-observation record must name a parent that exists."""
    ids = {r.id for r in store.records}
    for rec in store.records:
        if rec.freshness_tier is not None and rec.freshness_tier not in FRESHNESS_TIERS:
            raise ValueError(
                f"record {rec.id!r} has invalid freshness_tier {rec.freshness_tier!r}"
            )
        if rec.stage == "observation":
            continue
        if rec.parent_id is None or rec.parent_id not in ids:
            raise ValueError(
                f"record {rec.id!r} ({rec.stage}) has no parent in the store"
            )


def chain(store: Store, record_id: str) -> tuple[Record, ...]:
    """Walk parent pointers from the root observation to *record_id*."""
    by_id = {r.id: r for r in store.records}
    if record_id not in by_id:
        raise ValueError(f"no record {record_id!r}")
    walked: list[Record] = []
    current: Record | None = by_id[record_id]
    seen: set[str] = set()
    while current is not None:
        if current.id in seen:
            raise ValueError(f"cycle at {current.id!r}")
        seen.add(current.id)
        walked.append(current)
        current = by_id.get(current.parent_id) if current.parent_id else None
    walked.reverse()
    return tuple(walked)


def _replace(store: Store, record: Record) -> Store:
    return Store(
        schema_version=store.schema_version,
        records=tuple(record if r.id == record.id else r for r in store.records),
    )


def _append(store: Store, record: Record) -> Store:
    return Store(
        schema_version=store.schema_version,
        records=store.records + (record,),
    )


def promote(
    store: Store,
    record_id: str,
    target_stage: str,
    *,
    body: str,
    evidence_refs: tuple[str, ...] = (),
    operator_decision: str | None = None,
    new_id: str | None = None,
    source: str = "",
    timestamp: str = "",
    task_type: str = "",
    actor: str = "",
    capability: str = "",
    freshness_tier: str | None = None,
    last_verified: str | None = None,
) -> Store:
    """Return a new store with a child record at *target_stage*.

    The parent is left untouched. Skipping a stage, or promoting to
    ``core_rule`` without *operator_decision*, raises ``PromotionError``.
    """
    by_id = {r.id: r for r in store.records}
    parent = by_id.get(record_id)
    if parent is None:
        raise PromotionError(f"no record {record_id!r}")
    expected = _NEXT.get(parent.stage)
    if expected is None:
        raise PromotionError(f"{parent.stage} cannot be promoted further")
    if target_stage != expected:
        raise PromotionError(
            f"cannot promote {parent.stage} to {target_stage}; next stage is {expected}"
        )
    if target_stage == "core_rule" and not operator_decision:
        raise PromotionError(
            "core_rule requires an explicit operator_decision; "
            "frequency and model self-assessment never promote a rule"
        )
    if freshness_tier is not None and freshness_tier not in FRESHNESS_TIERS:
        raise ValueError(f"freshness_tier must be one of {FRESHNESS_TIERS}")
    child = Record(
        id=new_id or f"{target_stage}-{parent.id}",
        stage=target_stage,
        status="active",
        parent_id=parent.id,
        source=source or parent.source,
        timestamp=timestamp or parent.timestamp,
        task_type=task_type or parent.task_type,
        actor=actor or parent.actor,
        capability=capability or parent.capability,
        evidence_refs=evidence_refs or parent.evidence_refs,
        body=body,
        operator_decision=operator_decision,
        freshness_tier=(
            freshness_tier if freshness_tier is not None else parent.freshness_tier
        ),
        last_verified=(
            last_verified if last_verified is not None else parent.last_verified
        ),
    )
    return _append(store, child)


def auto_promote(
    store: Store,
    record_id: str,
    *,
    new_id: str,
    timestamp: str,
    evidence_refs: tuple[str, ...] | list[str],
    body: str | None = None,
    freshness_tier: str | None = None,
) -> Store:
    """Advance *record_id* by one stage up to ``AUTO_MAX_STAGE``.

    Never promotes to ``core_rule`` (which requires an explicit
    ``operator_decision`` via :func:`promote`) and requires non-empty
    *evidence_refs*. Records *timestamp* as ``last_verified``.
    """
    refs = tuple(str(r) for r in evidence_refs if str(r).strip())
    if not refs:
        raise PromotionError("auto_promote requires non-empty evidence_refs")
    by_id = {r.id: r for r in store.records}
    parent = by_id.get(record_id)
    if parent is None:
        raise PromotionError(f"no record {record_id!r}")
    next_stage = _NEXT.get(parent.stage)
    if next_stage is None:
        raise PromotionError(f"{parent.stage} cannot be promoted further")
    if STAGES.index(next_stage) > _AUTO_MAX_INDEX:
        raise PromotionError(
            f"auto_promote cannot promote beyond {AUTO_MAX_STAGE}; "
            "core_rule requires an explicit operator_decision"
        )
    return promote(
        store,
        record_id,
        next_stage,
        body=body if body is not None else parent.body,
        evidence_refs=refs,
        operator_decision=None,
        new_id=new_id,
        timestamp=timestamp,
        freshness_tier=freshness_tier,
        last_verified=timestamp,
    )


def discard(store: Store, record_id: str, *, reason: str) -> Store:
    """Return a new store with *record_id* marked discarded. Raw body is kept."""
    by_id = {r.id: r for r in store.records}
    rec = by_id.get(record_id)
    if rec is None:
        raise ValueError(f"no record {record_id!r}")
    updated = Record(
        id=rec.id,
        stage=rec.stage,
        status="discarded",
        parent_id=rec.parent_id,
        source=rec.source,
        timestamp=rec.timestamp,
        task_type=rec.task_type,
        actor=rec.actor,
        capability=rec.capability,
        evidence_refs=rec.evidence_refs + ((f"discard:{reason}",) if reason else ()),
        body=rec.body,
        operator_decision=rec.operator_decision,
        freshness_tier=rec.freshness_tier,
        last_verified=rec.last_verified,
    )
    return _replace(store, updated)


def supersede(
    store: Store, record_id: str, *, replacement_id: str, reason: str
) -> Store:
    """Mark *record_id* superseded (B13 contested facts). Body is kept."""
    by_id = {r.id: r for r in store.records}
    rec = by_id.get(record_id)
    if rec is None:
        raise ValueError(f"no record {record_id!r}")
    updated = Record(
        id=rec.id,
        stage=rec.stage,
        status="superseded",
        parent_id=rec.parent_id,
        source=rec.source,
        timestamp=rec.timestamp,
        task_type=rec.task_type,
        actor=rec.actor,
        capability=rec.capability,
        evidence_refs=rec.evidence_refs
        + (f"superseded-by:{replacement_id}", f"reason:{reason}"),
        body=rec.body,
        operator_decision=rec.operator_decision,
        freshness_tier=rec.freshness_tier,
        last_verified=rec.last_verified,
    )
    return _replace(store, updated)


def render(store: Store) -> str:
    lines = [f"Lesson store: {len(store.records)} record(s)."]
    if not store.records:
        lines.append("  Empty. Nothing is promoted from silence.")
        return "\n".join(lines)
    by_stage: dict[str, int] = {}
    for rec in store.records:
        by_stage[rec.stage] = by_stage.get(rec.stage, 0) + 1
    lines.append("  " + ", ".join(f"{s}={by_stage.get(s, 0)}" for s in STAGES))
    lines.append("")
    for rec in store.records:
        parent = f" ← {rec.parent_id}" if rec.parent_id else ""
        lines.append(f"{rec.stage:<18} {rec.status:<11} {rec.id}{parent}")
        if rec.capability:
            lines.append(f"  capability: {rec.capability}")
        if rec.body:
            lines.append(f"  {rec.body[:160]}")
    lines.append("")
    lines.append(
        "A Core Rule is created only by an explicit operator decision. "
        "Frequency of use and model self-assessment never promote a rule."
    )
    return "\n".join(lines)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def render_learned_rules(store: Store, *, max_bytes: int = 4096) -> str:
    """Render active records at stage ``lesson`` or higher as bounded Markdown.

    Output is strictly bounded to *max_bytes* UTF-8 bytes, truncating cleanly
    at a record boundary with a summary note if over budget.
    """
    if max_bytes <= 0:
        return ""

    header = (
        "---\n"
        "title: Learned Rules\n"
        "type: context\n"
        "tags: [system, learning, rules]\n"
        "---\n\n"
        "# Learned Rules\n\n"
        "Auto-maintained by the FrankenBrain learning loop (`src/lesson_memory.py`).\n"
        "Active records at stage `lesson` or higher (bounded context; "
        "Core Rules require an explicit operator decision).\n\n"
    )

    eligible = [
        (idx, rec)
        for idx, rec in enumerate(store.records)
        if rec.status == "active" and STAGES.index(rec.stage) >= _LESSON_MIN_INDEX
    ]
    eligible.sort(key=lambda item: (-STAGES.index(item[1].stage), item[0]))

    if not eligible:
        doc = header + "_No active lessons or rules yet._\n"
        return _truncate_utf8(doc, max_bytes)

    entries: list[str] = []
    for _, rec in eligible:
        meta_parts: list[str] = []
        if rec.freshness_tier:
            meta_parts.append(rec.freshness_tier)
        if rec.last_verified:
            meta_parts.append(f"verified {rec.last_verified}")
        meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
        body_line = " ".join(rec.body.split())
        entries.append(f"- **[{rec.stage}] `{rec.id}`**{meta}: {body_line}")

    full_doc = header + "\n".join(entries) + "\n"
    if len(full_doc.encode("utf-8")) <= max_bytes:
        return full_doc

    kept: list[str] = []
    total = len(entries)
    for i, entry in enumerate(entries):
        omitted = total - (i + 1)
        candidate_body = "\n".join(kept + [entry])
        if omitted > 0:
            note = (
                f"\n\n_Truncated: {omitted} additional record(s) omitted "
                f"to stay within {max_bytes}-byte budget._\n"
            )
            candidate = header + candidate_body + note
        else:
            candidate = header + candidate_body + "\n"
        if len(candidate.encode("utf-8")) <= max_bytes:
            kept.append(entry)
        else:
            break

    omitted = total - len(kept)
    note = (
        f"_Truncated: {omitted} additional record(s) omitted "
        f"to stay within {max_bytes}-byte budget._\n"
    )
    if kept:
        doc = header + "\n".join(kept) + "\n\n" + note
    else:
        doc = header + note

    return _truncate_utf8(doc, max_bytes)


def dump_store(store: Store) -> dict:
    return {
        "schema_version": store.schema_version,
        "records": [
            {
                "id": r.id,
                "stage": r.stage,
                "status": r.status,
                "parent_id": r.parent_id,
                "source": r.source,
                "timestamp": r.timestamp,
                "task_type": r.task_type,
                "actor": r.actor,
                "capability": r.capability,
                "evidence_refs": list(r.evidence_refs),
                "body": r.body,
                "operator_decision": r.operator_decision,
                "freshness_tier": r.freshness_tier,
                "last_verified": r.last_verified,
            }
            for r in store.records
        ],
    }


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Manual lesson memory: Observation → Hypothesis → Lesson."
    )
    p.add_argument("--store", type=Path, default=None, help="Path to the store JSON.")
    p.add_argument(
        "--validate",
        action="store_true",
        help="Validate schema and parent pointers; exit 1 on failure.",
    )
    p.add_argument(
        "--render-rules",
        type=Path,
        default=None,
        metavar="OUTPUT_PATH",
        help="Write bounded Markdown of active lessons/rules to OUTPUT_PATH.",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.store is None:
        parser.error("--store is required")
    try:
        store = load_store(args.store)
        if args.validate:
            validate_store(store)
            if args.render_rules is None:
                print("OK: lesson store schema and parent pointers valid.")
                return 0
        if args.render_rules is not None:
            content = render_learned_rules(store)
            args.render_rules.parent.mkdir(parents=True, exist_ok=True)
            args.render_rules.write_text(content, encoding="utf-8")
            print(
                f"OK: wrote {len(content.encode('utf-8'))} bytes to {args.render_rules}"
            )
            return 0
        print(render(store))
        return 0
    except ValueError as exc:
        print(f"INVALID store: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
