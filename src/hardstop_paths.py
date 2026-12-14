"""Literal sink exceptions and root-anchored protected hard-stop paths."""

import ntpath
import os
from pathlib import Path, PureWindowsPath

POSIX_SINKS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})


def is_sink(value: str, *, windows: bool | None = None) -> bool:
    """Only exact device names qualify; never allow their descendants."""
    return value in POSIX_SINKS or (
        (os.name == "nt" if windows is None else windows)
        and value.lower() in ("nul", "$null")
    )


def protected_path(path: str, root: str | Path) -> bool:
    # A literal Windows device can resolve to a different mount (\\.\NUL).
    # Keep the exception exact; '$null' is a real filename outside PowerShell.
    if is_sink(path) and path.lower() != "$null":
        return False
    for prefix in ("$HOME", "${HOME}"):  # Shells expand these like '~'.
        if path == prefix or path.startswith((prefix + "/", prefix + "\\")):
            path = str(Path.home()) + path[len(prefix) :]
    path = os.path.expanduser(path)
    if os.name == "nt":
        root = Path(root).resolve()
        path = str((root / path).resolve())
    if PureWindowsPath(str(root)).drive or PureWindowsPath(path).drive:
        target = ntpath.normcase(ntpath.normpath(ntpath.join(str(root), path)))
        base = ntpath.normcase(ntpath.normpath(str(root)))
        home = ntpath.normcase(str(Path.home().resolve()))
        relative = (
            ntpath.relpath(target, base)
            if ntpath.splitdrive(target)[0] == ntpath.splitdrive(base)[0]
            else ".."
        )
        home_relative = (
            ntpath.relpath(target, home)
            if ntpath.splitdrive(target)[0] == ntpath.splitdrive(home)[0]
            else ".."
        )
        parts = tuple(relative.replace("\\", "/").split("/"))
        home_parts = tuple(home_relative.replace("\\", "/").split("/"))
    else:
        base = Path(root).resolve()
        expanded = Path(os.path.expanduser(path.replace("\\", "/")))
        target = (base / expanded).resolve()
        parts = target.relative_to(base).parts if target.is_relative_to(base) else ()
        home = Path.home().resolve()
        home_parts = (
            target.relative_to(home).parts if target.is_relative_to(home) else ()
        )
    return _protected_parts(parts) or _protected_home(home_parts)


def _protected_parts(parts: tuple[str, ...]) -> bool:
    if not parts:
        return False
    if parts[0] in (".git", "hooks", ".claude-plugin", ".codex-plugin"):
        return True
    return (
        len(parts) == 2
        and parts[0] == ".claude"
        and parts[1].startswith("settings")
        and parts[1].endswith(".json")
    )


def _protected_home(parts: tuple[str, ...]) -> bool:
    return (
        parts == (".codex", "config.toml")
        # The engine pointer selects which core runs the hooks on Windows.
        or parts == (".config", "frankenbrain", "core")
        or (
            len(parts) == 3
            and parts[:2] == (".config", "opencode")
            and parts[2].startswith("opencode.json")
        )
        or _protected_parts(parts)
        and bool(parts and parts[0] == ".claude")
    )
