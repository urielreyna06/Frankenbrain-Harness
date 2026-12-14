"""Labeled-sample measurement of skill/agent selection and utility (T14).

``usage_report`` counts fires. ``skill_attribution`` measures context occupancy.
Neither answers the question B6 left open: **was the fire used, discarded, or a
misfire?** That is a judgement the harness does not record, so it needs a human
label -- and a label is only trustworthy next to the evidence it came from.

This module is the labeled-sample instrument:

- ``load_sample`` / ``validate_sample`` read a human-labelled sample of real
  fires and enforce the **positive control**: the ``docs`` misfire (B6) must be
  present and labelled ``misfire``, or the sample is rejected. A measurement
  that contradicts its own known case is not a measurement.
- ``resolve_provider`` resolves each fire to provider (vault / plugin / loose /
  unknown) and version, with a **version-at-fire** guard: a fire dated before a
  plugin update must not be reported as having run on the new version.
- ``mentor_drift_dispatches`` is the B1 probe: it counts ``mentor`` and
  ``doc-drift`` dispatches and the user text that preceded them. It counts, it
  does not judge -- labelling a "why does X work this way" moment is the
  operator's call.

The ``docs`` misfire's session transcript (``b94b08a1``) has rotated out of
``~/.claude/projects/``; the surviving primary evidence is the documented B6
sentence, which the fixtures carry verbatim.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

try:
    from src.capability_catalog import Catalog
    from src.usage_report import _AGENT_KEYS, _iter_json_lines, _name_from_input
    from src.usage_report import _tool_uses
except ImportError:  # pragma: no cover - direct-invocation fallback
    from capability_catalog import Catalog  # type: ignore
    from usage_report import (  # type: ignore
        _AGENT_KEYS,
        _iter_json_lines,
        _name_from_input,
        _tool_uses,
    )

#: The three labels a human can attach to a fire. ``unknown`` (the hook default)
#: is deliberately not here: an unlabelled fire is a fact, not a verdict.
LABELS = ("used", "discarded", "misfire")

#: The positive control (B6): the one fire in this corpus with a known label.
#: ``validate_sample`` requires a record matching this exactly.
POSITIVE_CONTROL = {"skill": "docs", "session_id": "b94b08a1", "label": "misfire"}

PROVIDER_KINDS = ("vault", "plugin", "loose", "unknown")

#: ``harvest.status`` note shape for a plugin update, e.g.
#: "actualizado 2026-08-23 desde 5.1.0". Used by version-at-fire resolution.
_UPDATE_NOTE_RE = re.compile(r"actualizado\s+(\d{4}-\d{2}-\d{2})\s+desde\s+(\S+)")

#: Namespace separator in transcript fire names (``plugin:skill``).
_NS_SEP = ":"

#: Agents whose selection B1 asks about. Descriptions are deliberately adjacent
#: (unexplained-reasoning vs stale-facts), so collision is the question.
MENTOR_DRIFT_AGENTS = ("mentor", "doc-drift")


class PositiveControlError(ValueError):
    """The labeled sample contradicts its own known case."""


@dataclass(frozen=True)
class SampleRecord:
    """One human-labelled fire, with the evidence the label came from."""

    session_id: str
    timestamp: str
    skill: str
    label: str
    labeler: str
    evidence_quote: str
    evidence_source: str
    provider: dict
    note: str = ""
    #: Router/selection decision for this fire: True = the skill was loaded
    #: (every real fire is), False = it was not selected. Calibration only.
    routed: bool = True


@dataclass(frozen=True)
class Sample:
    """The labeled sample: records plus the controls that validate them."""

    schema_version: str
    labels: tuple[str, ...]
    controls: dict
    records: tuple[SampleRecord, ...] = ()


@dataclass(frozen=True)
class ProviderResolution:
    """Where a fire's skill came from, and which version was live at the fire."""

    provider: str  # one of PROVIDER_KINDS
    name: str | None
    version: str | None
    version_at_fire: str | None
    source: str
    note: str = ""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _sample_from_dict(data: dict) -> Sample:
    """Parse and validate a sample dict. Raises ValueError on schema errors."""
    _require(data.get("schema_version") == "1", "schema_version must be '1'")
    raw_labels = data.get("labels")
    _require(isinstance(raw_labels, list), "labels must be a list")
    labels = tuple(raw_labels)
    _require(
        all(label in LABELS for label in labels),
        f"labels must be a subset of {LABELS}",
    )
    controls = data.get("controls")
    _require(isinstance(controls, dict), "controls must be an object")

    records: list[SampleRecord] = []
    for raw in data.get("records", []):
        _require(isinstance(raw, dict), "each record must be an object")
        label = raw.get("label")
        _require(label in LABELS, f"record label must be one of {LABELS}")
        provider = raw.get("provider")
        _require(isinstance(provider, dict), "record provider must be an object")
        _require(
            provider.get("kind") in PROVIDER_KINDS,
            f"provider.kind must be one of {PROVIDER_KINDS}",
        )
        routed = raw.get("routed", True)
        _require(isinstance(routed, bool), "record routed must be a boolean")
        records.append(
            SampleRecord(
                session_id=str(raw.get("session_id", "")),
                timestamp=str(raw.get("timestamp", "")),
                skill=str(raw.get("skill", "")),
                label=label,
                labeler=str(raw.get("labeler", "")),
                evidence_quote=str(raw.get("evidence_quote", "")),
                evidence_source=str(raw.get("evidence_source", "")),
                provider=provider,
                note=str(raw.get("note", "")),
                routed=routed,
            )
        )
    return Sample(
        schema_version=data["schema_version"],
        labels=labels,
        controls=controls,
        records=tuple(records),
    )


def load_sample(path: Path) -> Sample:
    """Read the labeled sample. A missing file is an empty sample, not an error."""
    if not Path(path).is_file():
        return Sample(schema_version="1", labels=LABELS, controls={})
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return Sample(schema_version="1", labels=LABELS, controls={})
    if not isinstance(data, dict):
        return Sample(schema_version="1", labels=LABELS, controls={})
    return _sample_from_dict(data)


def validate_sample(sample: Sample) -> None:
    """Enforce the positive control. Raises PositiveControlError when violated.

    The ``docs`` misfire is the one fire in this corpus with a known label. A
    sample that omits it, or labels it anything but ``misfire``, contradicts
    the documented evidence (B6) -- and a measurement that contradicts its own
    positive control is not a measurement.
    """
    control = sample.controls.get("positive", {})
    expected_skill = control.get("skill") or POSITIVE_CONTROL["skill"]
    expected_session = control.get("session_id") or POSITIVE_CONTROL["session_id"]
    expected_label = control.get("label") or POSITIVE_CONTROL["label"]

    match = [
        r
        for r in sample.records
        if r.skill == expected_skill and r.session_id == expected_session
    ]
    if not match:
        raise PositiveControlError(
            f"positive control missing: {expected_skill}/{expected_session} "
            f"must be present and labelled {expected_label!r}"
        )
    if match[0].label != expected_label:
        raise PositiveControlError(
            f"positive control mislabelled: {expected_skill}/{expected_session} "
            f"is {match[0].label!r}, expected {expected_label!r}"
        )


def count_labels(sample: Sample) -> dict[str, int]:
    """Label distribution across the sample. Zero labels are simply absent."""
    counts: dict[str, int] = {}
    for record in sample.records:
        counts[record.label] = counts.get(record.label, 0) + 1
    return counts


def calibration_summary(sample: Sample) -> dict[str, dict[str, int]]:
    """Per-skill agreement between the router decision and the human label.

    Predicted pass = ``routed`` (the skill was loaded); labelled pass = the
    human label is ``used`` (``discarded`` and ``misfire`` are labelled fail).

    - ``agreement``: prediction and label coincide.
    - ``false_pass``: loaded but labelled fail (a useless/misfired skill).
    - ``false_fail``: not loaded but labelled ``used`` (a needed skill omitted).

    The positive control is enforced first; a sample that contradicts it raises
    ``PositiveControlError``. Pure: does not alter any existing output.
    """
    validate_sample(sample)
    summary: dict[str, dict[str, int]] = {}
    for record in sample.records:
        row = summary.setdefault(
            record.skill, {"agreement": 0, "false_pass": 0, "false_fail": 0}
        )
        labelled_pass = record.label == "used"
        if record.routed == labelled_pass:
            row["agreement"] += 1
        elif record.routed:
            row["false_pass"] += 1
        else:
            row["false_fail"] += 1
    return summary


def _plugin_skills_root(plugin_root: Path) -> Path | None:
    """The ``skills/`` tree of a plugin root, or None when absent."""
    candidate = Path(plugin_root) / "skills"
    return candidate if candidate.is_dir() else None


def _plugin_namespace(plugin_root: Path) -> str | None:
    """The plugin's ``name`` from its manifest, or None when unreadable."""
    manifest = Path(plugin_root) / ".claude-plugin" / "plugin.json"
    if not manifest.is_file():
        return None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    name = data.get("name")
    return name if isinstance(name, str) and name else None


def _resolve_namespaced(
    namespace: str, name: str, installed: dict
) -> ProviderResolution | None:
    """Resolve ``ns:name`` against the installed plugin roots."""
    plugins = installed.get("plugins", [])
    for root in plugins:
        ns = _plugin_namespace(root)
        if ns != namespace:
            continue
        skills_root = _plugin_skills_root(root)
        if skills_root is not None and (skills_root / name).is_dir():
            versions = installed.get("plugin_versions", {})
            return ProviderResolution(
                provider="plugin",
                name=namespace,
                version=versions.get(namespace),
                version_at_fire=None,
                source=f"plugin:{namespace}",
            )
    return None


def _resolve_loose(
    name: str, installed: dict, vault_root: Path
) -> ProviderResolution | None:
    """Resolve a bare name against the loose skill tree and the vault."""
    for skills_root in installed.get("skills", []):
        item = Path(skills_root) / name
        if not item.is_dir():
            continue
        if item.is_symlink():
            target = item.resolve()
            if str(target).startswith(str(vault_root.resolve())):
                return ProviderResolution(
                    provider="vault",
                    name=name,
                    version=None,
                    version_at_fire=None,
                    source="symlink->vault",
                )
        return ProviderResolution(
            provider="loose",
            name=name,
            version=None,
            version_at_fire=None,
            source="loose dir",
        )
    return None


def _resolve_plugin_bare(name: str, installed: dict) -> ProviderResolution | None:
    """Resolve a bare name found in exactly one plugin's skills tree."""
    plugins = installed.get("plugins", [])
    hits: list[tuple[str, Path]] = []
    for root in plugins:
        ns = _plugin_namespace(root)
        skills_root = _plugin_skills_root(root)
        if skills_root is not None and (skills_root / name).is_dir():
            hits.append((ns or root.name, root))
    if not hits:
        return None
    versions = installed.get("plugin_versions", {})
    if len(hits) == 1:
        ns, _root = hits[0]
        return ProviderResolution(
            provider="plugin",
            name=ns,
            version=versions.get(ns),
            version_at_fire=None,
            source=f"plugin:{ns}",
        )
    names = ", ".join(sorted(ns for ns, _ in hits))
    return ProviderResolution(
        provider="plugin",
        name=hits[0][0],
        version=versions.get(hits[0][0]),
        version_at_fire=None,
        source=f"plugin:{hits[0][0]}",
        note=f"ambiguous: bare name present in {len(hits)} plugins ({names})",
    )


def _version_at_fire(
    plugin_name: str, timestamp: str, manifest: list | None
) -> tuple[str | None, str]:
    """Return ``(old_version, note)`` when the fire predates a plugin update.

    Reads the manifest piece's ``harvest.status`` for the documented update
    (e.g. "actualizado 2026-08-23 desde 5.1.0"). A fire dated before the update
    must not be reported as having run on the new version.
    """
    if not manifest or not timestamp:
        return None, ""
    try:
        fire_dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError:
        return None, ""
    for piece in manifest:
        if not isinstance(piece, dict):
            continue
        if piece.get("id") != plugin_name:
            continue
        status = (piece.get("harvest") or {}).get("status") or ""
        m = _UPDATE_NOTE_RE.search(status)
        if not m:
            continue
        try:
            update_dt = datetime.fromisoformat(m.group(1)).replace(tzinfo=None)
        except ValueError:
            continue
        if fire_dt.replace(tzinfo=None) < update_dt:
            return m.group(2), (
                f"fire predates update on {m.group(1)}; live version was "
                f"{m.group(2)}, not the current pin"
            )
    return None, ""


def resolve_provider(
    fire_name: str,
    timestamp: str,
    catalog: Catalog,
    manifest: list | None,
    installed: dict,
    *,
    vault_root: Path | None = None,
    plugin_versions: dict | None = None,
) -> ProviderResolution:
    """Resolve one fire to provider, version and version-at-fire.

    Resolution order (first match wins, strict and deterministic):

    1. Namespaced (``ns:name``) against installed plugin roots.
    2. The capability catalog (vault skills/agents).
    3. The loose skill tree (symlink into the vault -> vault; real dir -> loose).
    4. A bare name present in exactly one plugin's skills tree.
    5. Unknown -- never guessed.

    *installed* carries ``skills``, ``agents`` and ``plugins`` roots plus
    ``plugin_versions`` (name -> version). *manifest* is the harvest manifest
    piece list, used only for version-at-fire.
    """
    if plugin_versions is not None:
        installed = {**installed, "plugin_versions": plugin_versions}

    if _NS_SEP in fire_name:
        namespace, name = fire_name.split(_NS_SEP, 1)
        res = _resolve_namespaced(namespace, name, installed)
        if res is not None:
            old, note = _version_at_fire(namespace, timestamp, manifest)
            if old:
                res = ProviderResolution(
                    provider=res.provider,
                    name=res.name,
                    version=res.version,
                    version_at_fire=old,
                    source=res.source,
                    note=note,
                )
            return res

    cap = catalog.resolve(fire_name)
    if cap is not None:
        return ProviderResolution(
            provider="vault",
            name=fire_name,
            version=None,
            version_at_fire=None,
            source="capability catalog",
        )

    if vault_root is None:
        from src.workspace import resolve_default_vault

        vault_root, _ = resolve_default_vault()

    res = _resolve_loose(fire_name, installed, vault_root)
    if res is not None:
        return res

    res = _resolve_plugin_bare(fire_name, installed)
    if res is not None:
        old, note = _version_at_fire(res.name or "", timestamp, manifest)
        if old:
            res = ProviderResolution(
                provider=res.provider,
                name=res.name,
                version=res.version,
                version_at_fire=old,
                source=res.source,
                note=note,
            )
        return res

    return ProviderResolution(
        provider="unknown",
        name=None,
        version=None,
        version_at_fire=None,
        source="no match",
    )


def mentor_drift_dispatches(
    transcripts_root: Path,
) -> list[tuple[str, str, str]]:
    """Count ``mentor``/``doc-drift`` dispatches and the user text before each.

    Returns ``(session_id, agent, preceding_user_text)``. It counts and quotes;
    it does not judge whether the selection was right -- that is the operator's
    call (B1).
    """
    if not Path(transcripts_root).is_dir():
        return []
    found: list[tuple[str, str, str]] = []
    for path in sorted(Path(transcripts_root).rglob("*.jsonl")):
        if "subagents" in path.parts:
            continue
        records, _ = _iter_json_lines(path)
        for i, rec in enumerate(records):
            for block_input in _tool_uses(rec, ("Agent", "Task")):
                name = _name_from_input(block_input, _AGENT_KEYS)
                if name not in MENTOR_DRIFT_AGENTS:
                    continue
                quote = _preceding_user_text(records, i)
                found.append((path.stem, name, quote))
    return found


def _preceding_user_text(records: list[dict], index: int) -> str:
    """The last user-role text before *index*, or empty when none."""
    for rec in reversed(records[:index]):
        message = rec.get("message")
        content = (message.get("content") if isinstance(message, dict) else None) or (
            rec.get("content")
        )
        if isinstance(content, str) and content.strip():
            return content.strip()[:300]
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str) and text.strip():
                        return text.strip()[:300]
    return ""


def _provider_label_table(sample: Sample) -> list[str]:
    """Provider x label matrix. Zero cells are simply absent."""
    matrix: dict[str, dict[str, int]] = {}
    for record in sample.records:
        kind = record.provider.get("kind", "unknown")
        row = matrix.setdefault(kind, {})
        row[record.label] = row.get(record.label, 0) + 1
    lines = ["", "PROVIDER  " + "  ".join(f"{label.upper():>10}" for label in LABELS)]
    for kind in PROVIDER_KINDS:
        row = matrix.get(kind, {})
        cells = "  ".join(f"{row.get(label, 0):>10}" for label in LABELS)
        lines.append(f"{kind:<10}{cells}")
    return lines


def render(
    sample: Sample,
    *,
    resolutions: dict[str, ProviderResolution] | None = None,
    mentor_drift: list[tuple[str, str, str]] | None = None,
) -> str:
    """Format the labeled-sample report."""
    lines: list[str] = []
    counts = count_labels(sample)
    lines.append(f"Labeled sample: {len(sample.records)} record(s).")
    if counts:
        lines.append(
            "  " + ", ".join(f"{label}={counts.get(label, 0)}" for label in LABELS)
        )
    else:
        lines.append("  No labelled records. A sample without labels measures nothing.")

    lines.extend(_provider_label_table(sample))

    control = sample.controls.get("positive", {})
    if control:
        lines.append("")
        lines.append(
            f"Positive control: {control.get('skill')}/{control.get('session_id')} "
            f"must be {control.get('label')!r} -- enforced by validate_sample."
        )

    if resolutions:
        lines.append("")
        lines.append("Provider/version resolution:")
        for name, res in sorted(resolutions.items()):
            version = res.version or "-"
            at_fire = (
                f" (at fire: {res.version_at_fire})" if res.version_at_fire else ""
            )
            note = f"  [{res.note}]" if res.note else ""
            lines.append(f"  {name:<40} {res.provider:<8} {version}{at_fire}{note}")

    if mentor_drift is not None:
        lines.append("")
        lines.append("mentor vs doc-drift observation (B1 probe):")
        if not mentor_drift:
            lines.append("  No mentor or doc-drift dispatch in the current corpus.")
        for session, agent, quote in mentor_drift:
            lines.append(f"  {agent} fired in {session[:12]}")
            lines.append(f"    preceding user text: {quote[:120]}")

    lines.append("")
    lines.append(
        "Read with care. A label is a human judgement next to its evidence; "
        "occupancy is NOT usefulness -- a skill can be loaded for hundreds of "
        "turns and ignored throughout (that is what the `docs` misfire was)."
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Labeled-sample measurement of skill/agent selection and utility."
    )
    p.add_argument("--sample", type=Path, default=None, help="Path to the sample JSON.")
    p.add_argument(
        "--validate",
        action="store_true",
        help="Validate schema and the positive control; exit 1 on failure.",
    )
    p.add_argument(
        "--transcripts",
        type=Path,
        default=None,
        help="Claude Code transcript root for the mentor/doc-drift probe.",
    )
    p.add_argument(
        "--vault",
        type=Path,
        default=None,
        help="Vault root (default: workspace descriptor).",
    )
    p.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Harvest manifest JSON (default: vault 10_Specs/arquitectura/).",
    )
    p.add_argument(
        "--installed-dir",
        type=Path,
        action="append",
        dest="installed_dirs",
        default=None,
        help="Installed root (skills, agents or plugin). Repeatable.",
    )
    return p


def _default_installed() -> dict:
    home = Path.home()
    return {
        "skills": [home / ".claude" / "skills"],
        "agents": [home / ".claude" / "agents"],
        "plugins": (
            sorted((home / ".claude" / "plugins" / "cache").glob("*/**"))
            if (home / ".claude" / "plugins" / "cache").is_dir()
            else []
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.sample is None:
        parser.error("--sample is required")

    sample = load_sample(args.sample)
    if args.validate:
        try:
            validate_sample(sample)
        except PositiveControlError as exc:
            print(f"INVALID sample: {exc}", file=sys.stderr)
            return 1
        print("OK: sample schema and positive control valid.")
        return 0

    drift = None
    if args.transcripts is not None:
        drift = mentor_drift_dispatches(args.transcripts)
    print(render(sample, mentor_drift=drift))
    return 0


if __name__ == "__main__":
    sys.exit(main())
