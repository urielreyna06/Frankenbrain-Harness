"""One place that decides which vault a command is talking to, and says why.

Before this, a wrong vault path surfaced downstream as ``Note not found:
/no/existe/00_System/x.md`` -- a message that blames the note. The note was
never the problem; the vault was. That is the same failure the write guard hit
in 2026-08-10 and recorded in ``_vault._rejection_message``: the structured
answer was right and only the prose lied, which is the harder kind to notice.

So resolution refuses early and names three things: the path, the source that
chose it, and what is actually wrong with it. Knowing a path came from
``VAULT_ROOT`` rather than ``--vault`` is the difference between a one-second
fix and editing the wrong file.

The ``.frankenbrain/`` workspace descriptor **is** consulted (B19/M2): it is
the source of truth for the default vault, and ``src.workspace`` resolves it
before falling back to the legacy path. ``src.status`` reports the drift when
the descriptor disagrees with the vault actually in use.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path

try:
    from src._vault import DEFAULT_VAULT, DEFAULT_VAULT_SOURCE
    from src.workspace import resolve_default_vault
except ImportError:  # pragma: no cover - direct-invocation fallback
    from _vault import DEFAULT_VAULT, DEFAULT_VAULT_SOURCE  # type: ignore[no-redef]
    from workspace import resolve_default_vault  # type: ignore[no-redef]

MARKER_DIRECTORY = "00_System"
"""The folder that makes a directory recognisable as this project's vault."""

ENV_VAR = "VAULT_ROOT"


class VaultProblem(Exception):
    """The resolved path is not a usable vault. Names path, source and cause."""

    def __init__(self, path: Path, source: str, cause: str) -> None:
        self.path = path
        self.source = source
        self.cause = cause
        super().__init__(f"Vault from {source}: {path} -- {cause}")


@dataclass(frozen=True)
class Resolution:
    """What a resolution attempt found, without raising.

    ``src.status`` needs to report a broken vault rather than die on it, so the
    problem is data here and an exception in :func:`resolve_vault`.
    """

    path: Path
    source: str
    problem: VaultProblem | None


def _choose(explicit: str | None, core_root: Path | None = None) -> tuple[Path, str]:
    """Return the candidate path and the source that supplied it."""
    if explicit:
        return Path(explicit).expanduser(), "--vault"

    from_env = os.environ.get(ENV_VAR)
    if from_env:
        return Path(from_env).expanduser(), ENV_VAR

    if core_root is not None:
        return resolve_default_vault(core_root)
    return Path(DEFAULT_VAULT), DEFAULT_VAULT_SOURCE


def _inspect(path: Path, source: str) -> VaultProblem | None:
    """Return the first thing wrong with *path*, or None when it is usable."""
    if not path.exists():
        return VaultProblem(
            path,
            source,
            "does not exist. Check the path, or point " f"{ENV_VAR} at your vault.",
        )
    if not path.is_dir():
        return VaultProblem(path, source, "is not a directory.")
    if not (path / MARKER_DIRECTORY).is_dir():
        return VaultProblem(
            path,
            source,
            f"does not look like a vault: no {MARKER_DIRECTORY}/ inside it. "
            "If this is a fresh vault, run `python -m src.bootstrap_vault "
            f"--vault {path}` first.",
        )
    return None


def describe_resolution(
    explicit: str | None = None, *, core_root: Path | None = None
) -> Resolution:
    """Resolve without raising. For callers that report rather than fail."""
    path, source = _choose(explicit, core_root)
    return Resolution(path=path, source=source, problem=_inspect(path, source))


def resolve_vault(explicit: str | None = None) -> Path:
    """Return the vault to operate on.

    Precedence: explicit argument, then ``VAULT_ROOT``, then the workspace
    descriptor (or the legacy fallback when it is unusable).

    Raises:
        VaultProblem: the chosen path is missing, is not a directory, or does
            not carry the vault's structure.
    """
    resolution = describe_resolution(explicit)
    if resolution.problem is not None:
        raise resolution.problem
    return resolution.path


def resolve_vault_arg(explicit: str | None) -> Path:
    """Resolve the ``--vault`` argument through the shared precedence chain.

    Explicit argument, then ``VAULT_ROOT``, then the workspace descriptor
    (or the legacy fallback). Unlike :func:`resolve_vault` this does not
    validate the path: a reader that is about to fail with its own error
    (``Note not found``) must not be pre-empted by a vault check, and a
    caller that creates the vault (bootstrap) needs the path before it
    exists. This is the one call every CLI entry point uses so the preflight
    and the operation cannot disagree (T03).
    """
    return describe_resolution(explicit).path


def main(argv: list[str] | None = None) -> int:
    """Print the resolved vault path for scripts (the launcher) and exit.

    ``--print`` prints the chosen path even when it is not a usable vault,
    so a caller that must create the vault (bootstrap) or that runs its own
    checks (the launcher) can still see what was resolved. The exit code is
    0 whenever a path was resolved; the caller validates the path itself.
    """
    parser = argparse.ArgumentParser(
        description="Resolve the vault path through the shared precedence chain."
    )
    parser.add_argument(
        "--vault",
        default=None,
        help="Explicit vault path. Overrides VAULT_ROOT and the descriptor.",
    )
    parser.add_argument(
        "--core-root",
        type=Path,
        default=None,
        help="Resolve the default vault from this core's workspace descriptor.",
    )
    parser.add_argument(
        "--print",
        action="store_true",
        help="Print the resolved path and exit.",
    )
    args = parser.parse_args(argv)

    resolution = describe_resolution(args.vault, core_root=args.core_root)
    if args.print:
        print(resolution.path)
        return 0

    if resolution.problem is not None:
        print(f"Error: {resolution.problem}", file=sys.stderr)
        return 1
    print(resolution.path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
