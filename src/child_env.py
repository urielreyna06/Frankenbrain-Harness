"""Allowlist environment for child processes (harvest openbao IP-2).

Pure: copies only the named variables from a source mapping, fails with a
typed error when a required one is missing or empty, and never writes or logs
values (error messages carry names only). Callers list every variable the
child needs, including system ones such as ``PATH`` or ``SYSTEMROOT``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence


class ChildEnvError(ValueError):
    """A required variable is missing or empty. Names only, never values."""


def build_child_env(
    allow: Sequence[str],
    source: Mapping[str, str],
    required: Sequence[str],
) -> dict[str, str]:
    """Return ``{name: source[name]}`` for allowed names present in ``source``.

    Raises ``ChildEnvError`` if a ``required`` name is not allowed, absent or
    empty. Optional allowed variables that are absent or empty are skipped.
    """
    allowed = set(allow)
    not_allowed = sorted(set(required) - allowed)
    if not_allowed:
        raise ChildEnvError(f"required but not allowed: {', '.join(not_allowed)}")
    missing = sorted(name for name in set(required) if not source.get(name))
    if missing:
        raise ChildEnvError(f"missing or empty required: {', '.join(missing)}")
    return {name: source[name] for name in allow if source.get(name)}
