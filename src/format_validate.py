"""Parse every structured file the repo actually tracks, and fail if one breaks.

Design constraint, from the FrankenBrain-Lite audit (2026-09-08): the upstream
``validate`` step claimed to check YAML and TOML while doing no real parsing.
Here each format is handed to a real parser.

A format we *cannot* check is a failure, not a pass. When the parser for a
tracked format is not installed, the run reports it as a problem and exits
non-zero -- silently skipping it would let a broken file reach main behind a
green check.
"""

from __future__ import annotations

import argparse
import configparser
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence


class MissingDependency(RuntimeError):
    """A tracked format has no installed parser."""


@dataclass(frozen=True)
class Problem:
    """One file that did not parse, or could not be checked."""

    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def _import_yaml():
    """Indirection so tests can simulate PyYAML being absent."""
    import yaml  # noqa: PLC0415 -- imported lazily on purpose

    return yaml


def validate_json(text: str) -> None:
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(str(exc)) from exc


def validate_ini(text: str) -> None:
    try:
        configparser.ConfigParser().read_string(text)
    except configparser.Error as exc:
        raise ValueError(str(exc)) from exc


def validate_yaml(text: str) -> None:
    try:
        yaml = _import_yaml()
    except ImportError as exc:
        raise MissingDependency(
            "PyYAML is not installed, so tracked YAML cannot be validated. "
            "Add PyYAML to requirements.txt."
        ) from exc

    try:
        yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(str(exc)) from exc


VALIDATORS: dict[str, Callable[[str], None]] = {
    ".json": validate_json,
    ".ini": validate_ini,
    ".yaml": validate_yaml,
    ".yml": validate_yaml,
}


def validate_paths(paths: Iterable[Path], root: Path) -> list[Problem]:
    """Validate each path whose suffix has a registered parser."""
    problems: list[Problem] = []

    for relative in paths:
        validator = VALIDATORS.get(relative.suffix.lower())
        if validator is None:
            continue

        absolute = root / relative
        try:
            text = absolute.read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(Problem(relative.as_posix(), f"unreadable: {exc}"))
            continue

        try:
            validator(text)
        except MissingDependency as exc:
            problems.append(Problem(relative.as_posix(), str(exc)))
        except ValueError as exc:
            problems.append(Problem(relative.as_posix(), f"invalid: {exc}"))

    return problems


def tracked_paths(root: Path) -> list[Path]:
    import subprocess  # noqa: PLC0415

    result = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [Path(line) for line in result.stdout.splitlines() if line]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Parse every tracked structured file; fail on any that break."
    )
    parser.add_argument("--root", default=".", help="Repository root.")
    parser.add_argument(
        "--paths",
        nargs="*",
        help="Explicit paths to check. Defaults to every tracked file.",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    paths = (
        [Path(p) for p in args.paths] if args.paths is not None else tracked_paths(root)
    )
    problems = validate_paths(paths, root=root)

    checked = sum(1 for p in paths if p.suffix.lower() in VALIDATORS)
    if not problems:
        print(f"format-validate: {checked} file(s) parsed, 0 problem(s).")
        return 0

    print(f"format-validate: {len(problems)} problem(s) in {checked} file(s).")
    for problem in problems:
        print(f"  {problem}")
    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
