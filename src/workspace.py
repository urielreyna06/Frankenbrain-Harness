"""The workspace descriptor is the source of truth for where the vault lives.

B19/M2: before this module, the default vault was a hardcoded absolute path in
``src/_vault.py`` and ``.frankenbrain/frankenbrain-workspace.yaml`` was config
that nothing read. This module is the only place that decides the default vault
path: it reads the descriptor, and falls back to a documented legacy path only
when the descriptor is absent or unusable.
"""

from __future__ import annotations

from pathlib import Path

import yaml

DESCRIPTOR_RELATIVE_PATH = Path(".frankenbrain") / "frankenbrain-workspace.yaml"

#: Last-resort fallback for this machine when the descriptor is absent or
#: unusable. The descriptor is authoritative; this exists so a broken
#: descriptor degrades to the previous behaviour instead of a crash.
LEGACY_DEFAULT_VAULT = Path("/mnt/a/Obsidian/LLM_Workspace")

DESCRIPTOR_SOURCE = "the workspace descriptor"
FALLBACK_SOURCE = "the built-in fallback"


def _core_root() -> Path:
    """The core repository root, found from this module's own location."""
    return Path(__file__).resolve().parent.parent


def declared_vault(core_root: Path) -> Path | None:
    """The vault path the descriptor declares, resolved against *core_root*.

    Returns None when the descriptor is absent, unreadable, malformed, or does
    not declare a vault path. The path is not validated as a vault here; that
    is :func:`resolve_default_vault`'s job.
    """
    descriptor = Path(core_root) / DESCRIPTOR_RELATIVE_PATH
    try:
        data = yaml.safe_load(descriptor.read_text(encoding="utf-8"))
        raw = data["repos"]["vault"]["local_path"]
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (Path(core_root) / candidate).resolve()
    return candidate


def resolve_default_vault(core_root: Path | None = None) -> tuple[Path, str]:
    """Return ``(default vault path, source that supplied it)``.

    Precedence: the workspace descriptor, then the legacy fallback. The
    descriptor only wins when it points at a directory that looks like a vault
    (carries ``00_System/``); a stale or wrong path degrades to the fallback.
    """
    root = Path(core_root) if core_root is not None else _core_root()
    declared = declared_vault(root)
    if declared is not None and declared.is_dir() and (declared / "00_System").is_dir():
        return declared, DESCRIPTOR_SOURCE
    return LEGACY_DEFAULT_VAULT, FALLBACK_SOURCE


def declared_telemetry_path(core_root: Path) -> Path | None:
    """The telemetry path the descriptor declares, resolved against the vault.

    M06/TD14: the descriptor used to announce ``.frankenbrain/telemetry/
    events.jsonl`` while every writer used ``<vault>/.frankenbrain/
    telemetry.jsonl`` -- two destinations, neither authoritative. This is the
    one place that turns the declared path into a real one: it is resolved
    against the resolved vault, because telemetry is workspace activity data
    that lives with the vault, not with the core checkout.

    Returns None when the descriptor is absent, unreadable, malformed, or does
    not declare a telemetry path.
    """
    descriptor = Path(core_root) / DESCRIPTOR_RELATIVE_PATH
    try:
        data = yaml.safe_load(descriptor.read_text(encoding="utf-8"))
        raw = data["defaults"]["telemetry"]["path"]
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        return None
    vault, _ = resolve_default_vault(core_root)
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (vault / candidate).resolve()
    return candidate


def resolve_default_telemetry_path(
    core_root: Path | None = None,
) -> tuple[Path, str]:
    """Return ``(default telemetry path, source that supplied it)``.

    Precedence: the workspace descriptor, then the legacy fallback. The
    descriptor only wins when it declares a telemetry path; otherwise the
    historical ``<vault>/.frankenbrain/telemetry.jsonl`` is used so a broken
    descriptor degrades to the previous behaviour instead of a crash.
    """
    root = Path(core_root) if core_root is not None else _core_root()
    declared = declared_telemetry_path(root)
    if declared is not None:
        return declared, DESCRIPTOR_SOURCE
    return LEGACY_DEFAULT_VAULT / ".frankenbrain" / "telemetry.jsonl", FALLBACK_SOURCE


def declared_runtime(core_root: Path) -> str | None:
    """The actor runtime the descriptor declares (``defaults.runtime``), if any.

    M06/TD14: ``skill_logger`` used to hardcode ``claude-code`` as the actor
    runtime. The descriptor is the natural place for the real runtime; this
    returns it, or None when undeclared -- an absent value stays a fact, not a
    guessed harness name.
    """
    descriptor = Path(core_root) / DESCRIPTOR_RELATIVE_PATH
    try:
        data = yaml.safe_load(descriptor.read_text(encoding="utf-8"))
        raw = data["defaults"]["runtime"]
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        return None
    return raw if isinstance(raw, str) and raw else None
