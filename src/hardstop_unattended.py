"""D058: allowlist for shell commands in unattended lane mode.

Unattended, a command passes only if every simple command is read-only by
construction or is one of a few known writers whose path operands stay inside
the lane root. Anything else is denied; the caller fails closed on parse errors.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from src.hardstop_powershell import (
    ARCHIVE_COMMANDS,
    CONTENT_WRITERS,
    COPY_COMMANDS,
    EXPORT_ALIASES,
    MOVE_COMMANDS,
    NEW_ITEM_COMMANDS,
    RENAME_COMMANDS,
    TEE_COMMANDS,
    WEB_COMMANDS,
    _item_targets,
    command_name,
)

REDIRECTS = frozenset({">", ">>", "<", "<<", "<<<", "2>", "2>>", "&>", ">&"})
CD_NAMES = frozenset({"cd", "chdir", "pushd", "sl", "set-location", "push-location"})
POP_NAMES = frozenset({"popd", "pop-location"})
READ_ONLY = frozenset(
    (
        "ls cat head tail wc grep rg echo printf pwd true false test [ ] stat file "
        "which whoami basename dirname realpath readlink diff cut tr nl tree jq "
        "find get-content get-childitem get-item get-location select-string "
        "write-output write-host test-path resolve-path measure-object "
        "select-object sort-object split-path join-path gc gci dir type sls gl "
        "get-date"
    ).split()
)
FIND_WRITERS = frozenset(
    {
        "-delete",
        "-exec",
        "-execdir",
        "-ok",
        "-okdir",
        "-fprint",
        "-fprint0",
        "-fprintf",
        "-fls",
    }
)
GIT_READ = frozenset(
    "diff log show rev-parse ls-files blame describe grep cat-file rev-list "
    "shortlog ls-tree merge-base show-ref name-rev".split()
)
GIT_WRITE = frozenset({"add"})
GIT_BRANCH_FLAGS = frozenset(
    "--list -l -a --all -r --remotes -v -vv --show-current --merged --no-merged".split()
)
GIT_BAD_FLAG = re.compile(
    r"--output|--ext-diff|--exec-path|--open-files-in-pager|-O.*|--textconv"
)
PYTHON_NAMES = frozenset({"python", "python3"})
WRITER_TOOLS = frozenset({"pytest", "black"})
SAFE_SRC_MODULES = frozenset({"src.read_note"})
PYTEST_SWITCHES = frozenset(
    {"-q", "-v", "-x", "--disable-warnings", "--junitxml", "--basetemp"}
)
PYTEST_VALUE_OPTIONS = frozenset({"-k", "-m"})
PYTEST_PATH_OPTIONS = frozenset({"--junitxml", "--basetemp"})
BLACK_SWITCHES = frozenset({"--check", "--diff", "--quiet"})
# PowerShell writers whose destinations write_destinations models; the
# outside-root rule has already vetted (or denied) those destinations.
POWERSHELL_MODELLED = (
    CONTENT_WRITERS
    | COPY_COMMANDS
    | MOVE_COMMANDS
    | RENAME_COMMANDS
    | NEW_ITEM_COMMANDS
    | TEE_COMMANDS
    | ARCHIVE_COMMANDS
    | EXPORT_ALIASES
    | {"get-itemproperty"}
)
ALTERNATIVE = (
    "Use an allowlisted command (read-only, python -m src.read_note, pytest, "
    "black, git diff/log/add inside the lane) or run attended."
)


def _within(path: Path | None, root: Path) -> bool:
    return path is not None and (path == root or path.is_relative_to(root))


def _resolve(value: str, cwd: Path | None) -> Path | None:
    from src.hardstop import resolve_write_path

    return resolve_write_path(value, cwd)


def _operands_inside(
    args: list[str] | tuple[str, ...], cwd: Path | None, root: Path
) -> str | None:
    """Resolve every path operand, including symlinks under relative paths."""
    for arg in args:
        if arg == "--" or arg.startswith("-"):
            continue
        if not _within(_resolve(arg, cwd), root):
            return f"operand {arg!r} is outside the lane root"
    return None


def _writer_args(name: str, args: tuple[str, ...], cwd: Path, root: Path) -> str | None:
    """Accept only known switches and resolve each path or report destination."""
    switches = PYTEST_SWITCHES if name == "pytest" else BLACK_SWITCHES
    paths = PYTEST_PATH_OPTIONS if name == "pytest" else frozenset()
    values = PYTEST_VALUE_OPTIONS if name == "pytest" else frozenset()
    index = 0
    while index < len(args):
        arg = args[index]
        option, separator, value = arg.partition("=")
        if option in paths:
            if not separator:
                index += 1
                if index >= len(args):
                    return f"{option} requires a path"
                value = args[index]
            if not _within(_resolve(value, cwd), root):
                return f"destination {value!r} is outside the lane root"
        elif arg in values:
            index += 1
            if index >= len(args):
                return f"{arg} requires a value"
        elif name == "pytest" and arg.startswith("@"):
            return "pytest @argfile is not allowlisted"
        elif arg.startswith("-"):
            if arg not in switches:
                return f"{name} option {arg!r} is not allowlisted"
        elif not _within(_resolve(arg.split("::", 1)[0], cwd), root):
            return f"operand {arg!r} is outside the lane root"
        index += 1
    return None


def _strip_redirects(simple: tuple[str, ...]) -> tuple[str, ...]:
    kept: list[str] = []
    skip = False
    for token in simple:
        if skip:
            skip = False
        elif token in REDIRECTS:
            skip = True
        else:
            kept.append(token)
    return tuple(kept)


def _git(args: tuple[str, ...], cwd: Path | None, root: Path) -> str | None:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        flag = args[index]
        if flag == "-C" and index + 1 < len(args):
            cwd = _resolve(args[index + 1], cwd)
            if not _within(cwd, root):
                return f"git -C {args[index + 1]!r} leaves the lane root"
            index += 2
        elif flag in ("--no-pager", "-P", "--no-optional-locks"):
            index += 1
        else:
            return f"git option {flag!r} is not allowlisted"
    if index >= len(args):
        return "git without a subcommand"
    sub, rest = args[index], args[index + 1 :]
    if any(GIT_BAD_FLAG.fullmatch(arg) or arg.startswith("--output") for arg in rest):
        return "git option can write files or run programs"
    if sub in GIT_READ:
        return None
    if sub == "branch":
        flags = [arg for arg in rest if arg.startswith("-")]
        positional = [arg for arg in rest if not arg.startswith("-")]
        if all(flag in GIT_BRANCH_FLAGS for flag in flags) and (
            not positional or "--list" in flags or "-l" in flags
        ):
            return None
        return "git branch can only list"
    if sub in GIT_WRITE:
        if not _within(cwd, root):
            return "git write outside the lane root"
        if sub == "add":
            if any(
                arg.startswith("-")
                and arg not in {"-A", "--all", "-u", "--update", "--"}
                for arg in rest
            ):
                return "git add option is not allowlisted"
            return _operands_inside(rest, cwd, root)
    return f"git {sub} is not allowlisted"


def _tool(token: str, cwd: Path | None, root: Path | None) -> str | None:
    if not re.search(r"[\\/$]", token):
        return command_name(token)
    return None


def _check(
    tool_name: str, simple: tuple[str, ...], cwd: Path | None, root: Path | None
) -> str | None:
    name = _tool(simple[0], cwd, root)
    if name is None:
        return f"{simple[0]!r} is not a bare allowlisted command"
    args = simple[1:]
    bare = not re.search(r"[\\/$]", simple[0])
    powershell_read = tool_name == "PowerShell" and name.startswith("get-")
    if bare and (name in READ_ONLY or powershell_read):
        if name == "printf" and any(
            arg == "-v" or arg.startswith("-v") for arg in args
        ):
            return "printf -v can change shell variables"
        if name == "find" and FIND_WRITERS & set(args):
            return "find action can write or execute"
        if name == "rg" and any(
            arg.startswith(("--pre", "--hostname-bin")) for arg in args
        ):
            return "rg --pre/--hostname-bin executes programs"
        if name == "tree" and any(
            arg.startswith("--output") or re.fullmatch(r"-[^-]*o.*", arg)
            for arg in args
        ):
            return "tree -o writes to a file"
        if name == "file" and any(
            arg == "--compile" or re.fullmatch(r"-[^-]*C.*", arg) for arg in args
        ):
            return "file -C writes magic.mgc"
        return None
    if root is None:
        return "lane root unknown; writers are denied"
    if not _within(cwd, root):
        return "working directory unknown or outside the lane root"
    if tool_name == "PowerShell" and bare:
        if (
            name in POWERSHELL_MODELLED
            or (name.startswith("export-") and name != "export-modulemember")
            or (name in WEB_COMMANDS and _item_targets(name, args))
        ):
            return None
        if name == "rm":  # Remove-Item family, normalized by the parser.
            return _operands_inside(args, cwd, root)
    if bare and name == "git":
        return _git(args, cwd, root)
    if name in WRITER_TOOLS:
        return _writer_args(name, args, cwd, root)
    if name in PYTHON_NAMES:
        flags = 0
        while flags < len(args) and args[flags] in ("-u", "-B", "-I"):
            flags += 1
        if flags + 1 >= len(args) or args[flags] != "-m":
            return "python is allowed only as `python -m <module>`"
        module = args[flags + 1]
        if module not in SAFE_SRC_MODULES | WRITER_TOOLS:
            return f"python module {module!r} is not allowlisted"
        if module in WRITER_TOOLS:
            return _writer_args(module, args[flags + 2 :], cwd, root)
        return None
    return f"{simple[0]!r} is not allowlisted"


def _quoted_literal(token: str, command: Any) -> bool:
    """A quoted string opening a PowerShell statement is data, never executed."""
    if not isinstance(command, str) or not token:
        return False
    start = r"(?:^|[|;\n])\s*"
    text = re.escape(token)
    quoted = re.search(start + r"(['\"])" + text + r"\1", command)
    bare = re.search(start + text + r"(?:\s|$|[|;])", command)
    return bool(quoted and not bare)


def unattended_denial(
    tool_name: str, parsed: Any, tool_input: dict[str, Any]
) -> str | None:
    """Return the deny reason, or None when every command is allowlisted."""
    commands = getattr(parsed, "commands", None)
    if not commands:
        return "empty or unparseable command"
    root_value = os.environ.get("FBK_LANE_ROOT")
    root = (
        Path(root_value).resolve() if root_value and Path(root_value).is_dir() else None
    )
    cwd_value = tool_input.get("cwd") or root_value
    cwd: Path | None = Path(cwd_value).resolve() if cwd_value else None
    raw_heads = getattr(parsed, "raw_heads", None)
    for idx, raw in enumerate(commands):
        simple = _strip_redirects(raw)
        if not simple:
            continue
        if tool_name == "PowerShell" and _quoted_literal(
            simple[0], tool_input.get("command")
        ):
            continue
        if (
            tool_name == "PowerShell"
            and raw_heads is not None
            and idx < len(raw_heads)
            and re.search(r"[\\/$:]", raw_heads[idx])
        ):
            return f"{raw_heads[idx]!r} is not a bare allowlisted command"
        name = command_name(simple[0])
        if name in CD_NAMES:
            operands = [arg for arg in simple[1:] if not arg.startswith("-")]
            flags = len(simple) - 1 - len(operands)
            cwd = (
                _resolve(operands[0], cwd) if len(operands) == 1 and not flags else None
            )
            continue
        if name in POP_NAMES:
            cwd = None
            continue
        reason = _check(tool_name, simple, cwd, root)
        if reason:
            return reason
    return None
