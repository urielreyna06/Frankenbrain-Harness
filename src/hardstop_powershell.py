"""Conservative, non-executing classification of literal PowerShell commands.

This is deliberately a bounded lexer, not a PowerShell evaluator. Expressions,
script blocks, splatting, scripts and indirect execution require approval.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from src.hardstop_lane_types import WriteDestination

POWERSHELLS = frozenset({"pwsh", "powershell"})
REMOVE_COMMANDS = frozenset({"remove-item", "rm", "del", "erase", "rd", "ri", "rmdir"})
CONTENT_WRITERS = frozenset(
    {
        "set-content",
        "out-file",
        "add-content",
        "clear-content",
        "set-item",
        "sc",
        "ac",
        "clc",
        "si",
    }
)
# Anything that launches another command line hides it from this lexer.
INDIRECT_COMMANDS = POWERSHELLS | frozenset(
    {
        "invoke-expression",
        "iex",
        "invoke-command",
        "icm",
        "start-process",
        "saps",
        "start",
        "start-job",
        "sajb",
        "start-threadjob",
        "invoke-item",
        "ii",
        "cmd",
        "bash",
        "sh",
        "wsl",
        "wt",
        "conhost",
        "runas",
        "schtasks",
        "cscript",
        "wscript",
        "mshta",
        ".",
    }
)
COPY_COMMANDS = frozenset({"copy-item", "cp", "copy", "cpi"})
MOVE_COMMANDS = frozenset({"move-item", "mv", "move", "mi"})
RENAME_COMMANDS = frozenset({"rename-item", "ren", "rni"})
NEW_ITEM_COMMANDS = frozenset({"new-item", "ni"})
TEE_COMMANDS = frozenset({"tee-object", "tee"})
ARCHIVE_COMMANDS = frozenset({"expand-archive", "compress-archive"})
EXPORT_ALIASES = frozenset({"epcsv", "epal", "epsn"})
WEB_COMMANDS = frozenset(
    {"invoke-webrequest", "iwr", "invoke-restmethod", "irm", "curl", "wget"}
)
# Item cmdlets this module does not model; their aliases included.
UNMODELLED_ITEM_ALIASES = frozenset({"cli", "sp", "clp", "rp", "rnp", "cpp", "mp"})
PATH_OPTIONS = ("-path", "-literalpath", "-pspath", "-lp")
VALUE_OPTIONS = frozenset(
    {
        "-encoding",
        "-value",
        "-width",
        "-inputobject",
        "-erroraction",
        "-ea",
        "-warningaction",
        "-informationaction",
        "-stream",
        "-filter",
        "-include",
        "-exclude",
        "-credential",
        "-itemtype",
        "-type",
        "-uri",
        "-method",
        "-delimiter",
        "-depth",
        "-compressionlevel",
    }
)
SWITCH_OPTIONS = frozenset(
    {
        "-force",
        "-append",
        "-noclobber",
        "-nonewline",
        "-whatif",
        "-confirm",
        "-verbose",
        "-debug",
        "-passthru",
        "-asbytestream",
        "-recurse",
        "-container",
        "-notypeinformation",
        "-useculture",
        "-update",
        "-usebasicparsing",
    }
)


@dataclass(frozen=True)
class ParsedPowerShell:
    commands: tuple[tuple[str, ...], ...]
    ambiguous: bool = False
    pipelines: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()
    raw_heads: tuple[str, ...] = ()


def command_name(value: str) -> str:
    """Recognize Windows executables and module-qualified cmdlets on any host."""
    name = value.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name.removesuffix(".exe")


def expand_target(value: str) -> str:
    """Expand only known home/scratch variables; leave other expressions opaque."""
    variables = {
        "$home": str(Path.home()),
        "$env:userprofile": os.environ.get("USERPROFILE", str(Path.home())),
        "$env:fbk_lane_scratch": os.environ.get("FBK_LANE_SCRATCH", ""),
    }
    for prefix, replacement in variables.items():
        if value.lower() == prefix or value.lower().startswith(
            (prefix + "/", prefix + "\\")
        ):
            if replacement:
                return replacement + value[len(prefix) :].replace("\\", "/")
    return value.replace("\\", "/")


def _normalize_command(part: tuple[str, ...]) -> tuple[str, ...]:
    name, *raw_args = part
    args = [
        (
            "-" + arg[1:]
            if arg.startswith(("\u2013", "\u2014", "\u2015", "\u2212"))
            else arg
        )
        for arg in raw_args
    ]
    name = command_name(name)
    if name in REMOVE_COMMANDS:
        recursive = any(
            re.fullmatch(
                r"-r(?:e(?:c(?:u(?:r(?:s(?:e)?)?)?)?)?)?(?::.*)?", arg, re.IGNORECASE
            )
            for arg in args
        )
        return ("rm", *(("-r",) if recursive else ()), *_remove_operands(args))
    if name == "format-volume":
        return ("shred", *args)
    return (name, *args)


def _remove_operands(args: list[str]) -> list[str]:
    """Keep only paths and redirections; PowerShell options are not short flags."""
    kept: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        option, sep, value = arg.partition(":")
        if arg in (">", ">>") and index + 1 < len(args):
            kept.extend(args[index : index + 2])
            index += 1
        elif arg.startswith("-"):
            if option.lower() in PATH_OPTIONS:
                if sep:
                    kept.append(value)
                elif index + 1 < len(args):
                    index += 1
                    kept.append(args[index])
            elif option.lower() in VALUE_OPTIONS and not sep:
                index += 1
        else:
            kept.append(arg)
        index += 1
    return kept


def parse_powershell(command: Any) -> ParsedPowerShell:
    if not isinstance(command, str) or not command.strip():
        return ParsedPowerShell((), True)
    # Backtick escapes and computed expressions cannot be safely flattened.
    ambiguous = any(
        char in command
        for char in "`(){}@#\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f"
    ) or any(char.isspace() and char not in " \t\r\n" for char in command)
    ambiguous = ambiguous or bool(re.search(r"'[^']*\$[^']*'", command))
    lexer = shlex.shlex(command, posix=True, punctuation_chars="|;&<>\n")
    lexer.escape = ""  # Windows path backslashes are literal, unlike POSIX shlex.
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        tokens = tuple(lexer)
    except ValueError:
        return ParsedPowerShell((), True)
    commands: list[tuple[str, ...]] = []
    pipelines: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    raw_heads: list[str] = []
    current: list[str] = []
    prior_pipe: tuple[str, ...] | None = None

    def flush(separator: str | None) -> None:
        nonlocal prior_pipe
        raw_heads.append(current[0])
        simple = _normalize_command(tuple(current))
        commands.append(simple)
        if prior_pipe:
            pipelines.append((prior_pipe, simple))
        prior_pipe = simple if separator == "|" else None
        current.clear()

    for token in tokens:
        if token == "&" and not current:
            continue  # Literal invocation; a variable command stays ambiguous below.
        if token in (";", "\n", "|", "&&", "||"):
            if current:
                flush(token)
            continue
        if token in ("&", "<") or (
            token and all(c in "|;&<>" for c in token) and token not in (">", ">>")
        ):
            ambiguous = True
        current.append(token)
    if current:
        flush(None)
    for part in commands:
        if part[0] in INDIRECT_COMMANDS or part[0].endswith(".ps1"):
            ambiguous = True
        if _unmodelled_item_command(part[0]):
            ambiguous = True
        if any(
            ("$" in expand_target(arg) and arg.lower() != "$null") or "@" in arg
            for arg in part
        ):
            ambiguous = True
    if tokens and tokens[-1] in ("|", "&&", "||", ">", ">>", "&"):
        ambiguous = True
    parsed = ParsedPowerShell(
        tuple(commands), ambiguous, tuple(pipelines), tuple(raw_heads)
    )
    targets = write_destinations(parsed, Path.cwd())
    uncertain_targets = any(
        target.cwd is None
        or "::" in target.path
        or target.path.startswith("//./")
        or any(char in target.path for char in "*?[],")
        or "$" in target.path
        # HKCU:, Env:, Function: ... are providers, not filesystem paths.
        or re.match(r"[A-Za-z]{2,}:", target.path)
        for target in targets
    )
    return replace(parsed, ambiguous=ambiguous or bool(uncertain_targets))


def _unmodelled_item_command(name: str) -> bool:
    """Fail closed: any non-read item cmdlet without a modelled destination."""
    verb, _, noun = name.partition("-")
    modelled = COPY_COMMANDS | MOVE_COMMANDS | RENAME_COMMANDS | NEW_ITEM_COMMANDS
    if name in UNMODELLED_ITEM_ALIASES:
        return True
    return (
        noun.startswith("item")
        and verb not in ("get", "remove", "set")
        and name not in modelled
    ) or (noun.startswith("itemproperty") and verb != "get")


def _content_targets(args: tuple[str, ...]) -> tuple[str, ...]:
    named: list[str] = []
    positional: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        option, sep, _ = arg.lower().partition(":")
        if option in ("-path", "-literalpath", "-filepath", "-pspath", "-lp"):
            if sep:
                named.append(arg[len(option) + 1 :])
            elif index + 1 < len(args):
                index += 1
                named.append(args[index])
            else:
                return ("$UNKNOWN",)
        elif option in VALUE_OPTIONS:
            if not sep:
                index += 1
        elif arg.startswith("-"):
            if option not in SWITCH_OPTIONS:
                return ("$UNKNOWN",)  # Unknown parameter binding could hide a path.
        elif arg in (">", ">>"):
            index += 1
        else:
            positional.append(arg)
        index += 1
    return tuple(named) or tuple(positional[:1]) or ("$UNKNOWN",)


UNKNOWN = ("$UNKNOWN",)


def _bind(
    args: tuple[str, ...], named: dict[str, str], positions: tuple[str, ...]
) -> dict[str, list[str]] | None:
    """Bind named, then positional, parameters; None when binding is uncertain."""
    bound: dict[str, list[str]] = {}
    positional: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        option, sep, value = arg.partition(":")
        option = option.lower()
        if arg in (">", ">>"):
            index += 1  # Redirect targets are collected separately.
        elif arg.startswith("-") and (option in named or option in VALUE_OPTIONS):
            if not sep:
                if index + 1 >= len(args):
                    return None
                index += 1
                value = args[index]
            if option in named:
                bound.setdefault(named[option], []).append(value)
        elif arg.startswith("-"):
            if option not in SWITCH_OPTIONS:
                return None  # Unknown or abbreviated parameter could hide a path.
        else:
            positional.append(arg)
        index += 1
    free = [key for key in positions if key not in bound]
    if len(positional) > len(free):
        return None
    for key, value in zip(free, positional):
        bound[key] = [value]
    return bound


def _parent_join(path: str, name: str) -> str:
    parent = path.replace("\\", "/").rstrip("/").rpartition("/")[0]
    return f"{parent}/{name}" if parent else name


def _native_download_targets(name: str, args: tuple[str, ...]) -> tuple[str, ...]:
    """curl.exe -o/--output and wget.exe -O/--output-document."""
    short, long = ("-o", "--output") if name == "curl" else ("-O", "--output-document")
    targets: list[str] = []
    for index, arg in enumerate(args):
        if arg in (short, long):
            targets.append(args[index + 1] if index + 1 < len(args) else "$UNKNOWN")
        elif arg.startswith(long + "="):
            targets.append(arg.split("=", 1)[1])
        elif re.fullmatch(r"-[A-Za-z]+", arg) and short[1] in arg[1:]:
            targets.append("$UNKNOWN")  # Grouped short flags; binding is unclear.
    return tuple(targets)


def _item_targets(name: str, args: tuple[str, ...]) -> tuple[str, ...]:
    """Destinations of item, download, archive and export cmdlets."""
    paths = {option: "path" for option in PATH_OPTIONS}
    if name in COPY_COMMANDS | MOVE_COMMANDS:
        bound = _bind(args, {**paths, "-destination": "dest"}, ("path", "dest"))
        if not bound or "dest" not in bound or "path" not in bound:
            return UNKNOWN
        sources = tuple(bound["path"]) if name in MOVE_COMMANDS else ()
        return sources + tuple(bound["dest"])
    if name in RENAME_COMMANDS:
        bound = _bind(args, {**paths, "-newname": "new"}, ("path", "new"))
        if not bound or "new" not in bound or "path" not in bound:
            return UNKNOWN
        source, new = bound["path"][0], bound["new"][0]
        return (source, _parent_join(source, new))
    if name in NEW_ITEM_COMMANDS:
        bound = _bind(args, {**paths, "-name": "name", "-value": "v"}, ("path",))
        if not bound or not ("path" in bound or "name" in bound):
            return UNKNOWN
        if "name" not in bound:
            return tuple(bound["path"])
        return tuple(
            f"{base.rstrip('/')}/{leaf}"
            for base in bound.get("path", ["."])
            for leaf in bound["name"]
        )
    if name in TEE_COMMANDS:
        named = {**paths, "-filepath": "path", "-variable": "var"}
        bound = _bind(args, named, ("path",))
        if bound and "path" not in bound and "var" in bound:
            return ()
        return tuple(bound["path"]) if bound and "path" in bound else UNKNOWN
    if name in ARCHIVE_COMMANDS:
        bound = _bind(args, {**paths, "-destinationpath": "dest"}, ("path", "dest"))
        return tuple(bound["dest"]) if bound and "dest" in bound else UNKNOWN
    if (name.startswith("export-") and name != "export-modulemember") or (
        name in EXPORT_ALIASES
    ):
        named = {**paths, "-filepath": "path", "-outputmodule": "path"}
        bound = _bind(args, named, ("path",))
        return tuple(bound["path"]) if bound and "path" in bound else UNKNOWN
    targets: list[str] = []
    for index, arg in enumerate(args):
        option, sep, value = arg.partition(":")
        option = option.lower()
        is_outfile = option in ("-outfile", "-destinationpath") or (
            name in WEB_COMMANDS and len(option) >= 5 and "-outfile".startswith(option)
        )
        if is_outfile:
            if sep:
                targets.append(value)
            else:
                targets.append(args[index + 1] if index + 1 < len(args) else "$UNKNOWN")
    if name in ("curl", "wget"):
        targets.extend(_native_download_targets(name, args))
    return tuple(targets)


def write_destinations(
    parsed: ParsedPowerShell, cwd: Path | None
) -> tuple[WriteDestination, ...]:
    paths: list[WriteDestination] = []
    for simple in parsed.commands:
        name, *args = simple
        if name in (
            "cd",
            "chdir",
            "set-location",
            "sl",
            "pushd",
            "popd",
            "push-location",
            "pop-location",
        ):
            # Do not assume the original cwd after PowerShell changes location.
            cwd = None
        targets = tuple(
            simple[i + 1] for i, arg in enumerate(simple[:-1]) if arg in (">", ">>")
        )
        if name in CONTENT_WRITERS:
            targets += _content_targets(tuple(args))
        targets += _item_targets(name, tuple(args))
        paths.extend(
            WriteDestination(
                "/dev/null" if target.lower() == "$null" else expand_target(target), cwd
            )
            for target in targets
        )
    return tuple(paths)
