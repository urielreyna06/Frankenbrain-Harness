"""Mechanical PreToolUse stop for the orchestration lane's first cut."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shlex
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.hardstop_lane_types import Policy, WriteDestination
from src.hardstop_unattended import ALTERNATIVE, unattended_denial
from src.hardstop_paths import is_sink, protected_path as _protected_path
from src.hardstop_powershell import (
    POWERSHELLS,
    command_name,
    parse_powershell,
    write_destinations,
)

CORE_ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = CORE_ROOT / "config/hardstop-policy.json"
SHELLS = (
    frozenset({"bash", "sh"}) | POWERSHELLS | frozenset({"pwsh.exe", "powershell.exe"})
)
SEPARATORS = frozenset({"|", ";", "&&", "||", "&", "(", ")"})
REDIRECTS = frozenset({">", ">>", "<", "<<", "<<<", "2>", "2>>", "&>", ">&"})
WRITE_REDIRECTS = frozenset({">", ">>", "2>", "2>>", "&>", ">&"})
AMBIGUOUS_REASON = "Command structure is ambiguous and cannot be safely classified."
AMBIGUOUS_ALTERNATIVE = "Use explicit, inspectable commands in an attended session."
INLINE_INTERPRETERS = frozenset({"python", "python3", "node", "perl", "ruby"})


def _copy_destinations(args: tuple[str, ...]) -> list[str]:
    """Destinations of cp/mv/install/ln: the -t directory, else the last operand."""
    destinations = [
        args[index + 1]
        for index, arg in enumerate(args[:-1])
        if arg in ("-t", "--target-directory")
    ]
    destinations.extend(
        arg[2:] for arg in args if arg.startswith("-t") and len(arg) > 2
    )
    destinations.extend(
        arg.split("=", 1)[1] for arg in args if arg.startswith("--target-directory=")
    )
    if args and not any(
        arg in ("-t", "--target-directory")
        or arg.startswith(("-t", "--target-directory="))
        for arg in args
    ):
        destinations.append(args[-1])
    return destinations


@dataclass(frozen=True)
class ParsedBash:
    commands: tuple[tuple[str, ...], ...]
    ambiguous: bool = False
    pipelines: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class Verdict:
    action: str
    rule_id: str | None = None
    reason: str | None = None
    alternative: str | None = None


def resolve_write_path(path: str, cwd: Path | None) -> Path | None:
    """Resolve a literal write target, rejecting unknown shell expansion."""
    if cwd is None or not isinstance(path, str) or not path:
        return None
    expanded = path
    for variable in ("HOME", "FBK_LANE_SCRATCH"):
        value = os.environ.get(variable)
        for prefix in (f"${variable}", f"${{{variable}}}"):
            if expanded == prefix or expanded.startswith(prefix + "/"):
                if not value:
                    return None
                expanded = value + expanded[len(prefix) :]
                break
    expanded = os.path.expanduser(expanded)
    if "$" in expanded or "`" in expanded:
        return None
    target = Path(expanded)
    return (target if target.is_absolute() else cwd / target).resolve()


def effective_cwd(simple: tuple[str, ...], cwd: Path | None) -> Path | None:
    if simple and Path(simple[0]).name == "popd":
        return None
    if simple and Path(simple[0]).name in ("cd", "pushd"):
        return (
            resolve_write_path(simple[1], cwd)
            if len(simple) == 2 and simple[1] != "-"
            else None
        )
    return cwd


def extract_write_destinations(
    tool_name: str, tool_input: dict[str, Any]
) -> tuple[WriteDestination, ...]:
    """Find destinations only; source operands of copy commands are excluded."""
    cwd_value = tool_input.get("cwd") or os.environ.get("FBK_LANE_ROOT")
    cwd = Path(cwd_value).resolve() if cwd_value else None
    paths: list[WriteDestination] = []
    if tool_name == "PowerShell":
        return write_destinations(parse_powershell(tool_input.get("command")), cwd)
    if tool_name == "apply_patch":
        patch = tool_input.get("command", "")
        if not isinstance(patch, str):
            return (WriteDestination("$UNKNOWN", cwd),)
        names = re.findall(
            r"^\*\*\* (?:Update|Add|Delete) File: (.+)$|^\*\*\* Move to: (.+)$",
            patch,
            re.MULTILINE,
        )
        destinations = [WriteDestination(left or right, cwd) for left, right in names]
        known_headers = ("*** Begin Patch", "*** End Patch", "*** End of File")
        for line in patch.splitlines():
            if line.startswith("*** ") and not (
                line in known_headers
                or re.match(r"\*\*\* (?:Update|Add|Delete) File: ", line)
                or line.startswith("*** Move to: ")
            ):
                destinations.append(WriteDestination("$UNKNOWN", cwd))
        return tuple(destinations)
    if tool_name != "Bash":
        names = [tool_input.get(key) for key in ("file_path", "path", "notebook_path")]
        if tool_name == "MultiEdit":
            names.extend(
                edit.get("file_path")
                for edit in tool_input.get("edits", [])
                if isinstance(edit, dict)
            )
        return tuple(
            WriteDestination(name, cwd)
            for name in names
            if isinstance(name, str) and name
        )
    command = tool_input.get("command", "")
    if not isinstance(command, str):
        return (WriteDestination("$UNKNOWN", cwd),)
    command = re.sub(r"\b(cd|pushd)\s+\$\([^)]*\)", r"\1 $UNKNOWN", command)
    parsed = parse_bash(command)
    for part in parsed.commands:
        simple = _unwrap(part)
        if not simple:
            continue
        if Path(simple[0]).name in ("cd", "pushd", "popd"):
            cwd = effective_cwd(simple, cwd)
            continue
        destinations: list[str] = []
        destinations.extend(
            simple[index + 1]
            for index, arg in enumerate(simple[:-1])
            if arg in WRITE_REDIRECTS
        )
        name = Path(simple[0]).name
        args = simple[1:]
        if name in ("cp", "mv", "install", "ln"):
            destinations.extend(_copy_destinations(args))
        elif name in ("tee", "touch", "mkdir"):
            destinations.extend(arg for arg in args if not arg.startswith("-"))
        elif name == "sponge" and args:
            destinations.append(args[-1])
        elif name == "sed" and any(arg.startswith("-i") for arg in args) and args:
            destinations.append(args[-1])
        elif name == "rsync" and args:
            destinations.append(args[-1])
        elif name == "dd":
            destinations.extend(arg[3:] for arg in args if arg.startswith("of="))
        elif name == "tar" and any(
            arg == "--extract"
            or (arg.startswith("-") and "x" in arg)
            or (index == 0 and "x" in arg and not arg.startswith("-"))
            for index, arg in enumerate(args)
        ):
            destinations.extend(
                args[index + 1]
                for index, arg in enumerate(args[:-1])
                if arg in ("-C", "--directory")
            )
            destinations.extend(
                arg.split("=", 1)[1] for arg in args if arg.startswith("--directory=")
            )
            if any(re.fullmatch(r"-?[A-Za-z]*C[A-Za-z]*", arg) for arg in args):
                destinations.append("$UNKNOWN")
        elif name == "unzip":
            destinations.extend(
                args[index + 1] for index, arg in enumerate(args[:-1]) if arg == "-d"
            )
            destinations.extend(
                arg[2:] for arg in args if arg.startswith("-d") and len(arg) > 2
            )
        paths.extend(WriteDestination(path, cwd) for path in destinations)
    return tuple(paths)


def load_policy(path: str | Path) -> Policy:
    """Load and validate a policy before it can affect tool decisions."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise ValueError("policy requires a rules list")
    rules = data["rules"]
    seen: set[str] = set()
    for rule in rules:
        if not isinstance(rule, dict):
            raise ValueError("each rule must be an object")
        for key in ("id", "class", "tools", "matcher", "reason", "alternative"):
            if not rule.get(key):
                raise ValueError(f"rule requires {key}")
        if rule["class"] not in ("destructive", "edge", "major"):
            raise ValueError(f"invalid class: {rule['class']}")
        if rule["id"] in seen:
            raise ValueError(f"duplicate rule id: {rule['id']}")
        if not isinstance(rule["tools"], list) or not isinstance(rule["matcher"], dict):
            raise ValueError("rule tools and matcher have invalid types")
        if rule["matcher"].get("kind") == "file-class":
            globs = rule["matcher"].get("globs")
            if (
                not isinstance(globs, list)
                or not globs
                or not all(isinstance(item, str) and item for item in globs)
            ):
                raise ValueError("file-class requires globs")
        seen.add(rule["id"])
    roots = data.get("allowed_write_roots", [])
    if not isinstance(roots, list) or not all(isinstance(item, str) for item in roots):
        raise ValueError("allowed_write_roots must be a list of strings")
    expanded = tuple(
        (
            item
            if is_sink(item, windows=True)
            else os.path.expandvars(os.path.expanduser(item))
        )
        for item in roots
        if is_sink(item, windows=True)
        or not (
            re.fullmatch(r"\$[A-Z_][A-Z0-9_]*", item)
            and os.path.expandvars(item) == item
        )
    )
    if any(
        not is_sink(item, windows=True) and not Path(item).is_absolute()
        for item in expanded
    ):
        raise ValueError("allowed_write_roots must contain absolute paths")
    return Policy(tuple(rules), expanded)


def _strip_heredocs(command: str) -> tuple[str, bool]:
    """Discard heredoc bodies so their text cannot be mistaken for commands."""
    lines = command.splitlines(keepends=True)
    kept: list[str] = []
    index = 0
    ambiguous = False
    while index < len(lines):
        line = lines[index]
        kept.append(line.rstrip("\r\n") + (" ; " if line.endswith("\n") else ""))
        lexer = shlex.shlex(line, posix=True, punctuation_chars="<>")
        lexer.whitespace_split = True
        lexer.commenters = "#"
        try:
            tokens = list(lexer)
        except ValueError:
            return "".join(kept), True
        delimiters: list[tuple[str, bool]] = []
        for position, token in enumerate(tokens):
            if token != "<<":
                continue
            if position + 1 >= len(tokens):
                ambiguous = True
                continue
            marker = tokens[position + 1]
            strip_tabs = marker.startswith("-")
            delimiter = marker[1:] if strip_tabs else marker
            if not re.fullmatch(r"\w+", delimiter):
                ambiguous = True
                continue
            delimiters.append((delimiter, strip_tabs))
        index += 1
        for delimiter, strip_tabs in delimiters:
            while index < len(lines):
                body = lines[index].rstrip("\r\n")
                index += 1
                if (body.lstrip("\t") if strip_tabs else body) == delimiter:
                    break
            else:
                ambiguous = True
    return "".join(kept), ambiguous


def parse_bash(command: str) -> ParsedBash:
    """Split inspectable shell commands; mark uncertain syntax as ambiguous."""
    if not isinstance(command, str) or not command.strip():
        return ParsedBash(())
    source, ambiguous = _strip_heredocs(command)
    if "`" in source or "$(" in source or "<(" in source or ">( " in source:
        ambiguous = True
    lexer = shlex.shlex(source, posix=True, punctuation_chars="|;&()<>")
    lexer.whitespace_split = True
    lexer.commenters = "#"
    try:
        tokens = list(lexer)
    except ValueError:
        return ParsedBash((), True)
    commands: list[tuple[str, ...]] = []
    pipelines: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    current: list[str] = []
    prior_pipe: tuple[str, ...] | None = None
    pending_redirect: str | None = None
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == ">&" and index < len(tokens) and tokens[index].isdigit():
            if current and current[-1].isdigit():
                current.pop()
            index += 1
            continue
        if token in SEPARATORS:
            if current:
                simple = tuple(current)
                commands.append(simple)
                if prior_pipe:
                    pipelines.append((prior_pipe, simple))
                prior_pipe = simple if token == "|" else None
                current = []
            elif token not in ("(", ")"):
                ambiguous = True
            if token == "&":
                ambiguous = True
            continue
        if token in REDIRECTS:
            if token in WRITE_REDIRECTS and current and current[-1].isdigit():
                current.pop()
            inner = _unwrap(tuple(current)) if current else ()
            if token == "<<" and inner and command_name(inner[0]) in SHELLS:
                ambiguous = True
            pending_redirect = token
            continue
        if token and all(char in "|;&()<>" for char in token):
            ambiguous = True
            continue
        if pending_redirect:
            current.extend((pending_redirect, token))
            pending_redirect = None
        else:
            current.append(token)
    if current:
        simple = tuple(current)
        commands.append(simple)
        if prior_pipe:
            pipelines.append((prior_pipe, simple))
    if pending_redirect or (tokens and tokens[-1] in ("|", "&&", "||", "&")):
        ambiguous = True
    for simple in commands:
        inner = _unwrap(simple)
        if inner and command_name(inner[0]) in SHELLS | {"eval"}:
            ambiguous = True
    return ParsedBash(tuple(commands), ambiguous, tuple(pipelines))


def _unwrap(simple: tuple[str, ...]) -> tuple[str, ...]:
    """Expose a command behind common execution wrappers."""
    args = simple
    while args:
        wrapper = Path(args[0]).name
        rest = args[1:]
        if wrapper not in (
            "command",
            "exec",
            "nohup",
            "time",
            "xargs",
            "env",
            "nice",
            "timeout",
            "stdbuf",
        ):
            return args
        index = 0
        while index < len(rest):
            arg = rest[index]
            if arg == "--":
                index += 1
                break
            if wrapper == "env" and ("=" in arg and not arg.startswith("-")):
                index += 1
                continue
            if wrapper == "timeout" and not arg.startswith("-"):
                index += 1  # duration
                break
            if wrapper in ("nice", "timeout", "stdbuf", "exec", "time", "xargs", "env"):
                value_options = {
                    "nice": ("-n", "--adjustment"),
                    "timeout": ("-s", "--signal", "-k", "--kill-after"),
                    "stdbuf": ("-i", "-o", "-e"),
                    "exec": ("-a",),
                    "time": ("-f", "-o"),
                    "xargs": (
                        "-I",
                        "-L",
                        "-n",
                        "-P",
                        "-s",
                        "-d",
                        "--max-args",
                        "--max-procs",
                        "--replace",
                    ),
                    "env": ("-u", "--unset", "-C", "--chdir"),
                }[wrapper]
                if arg in value_options:
                    index += 2
                    continue
            if wrapper == "stdbuf" and re.fullmatch(r"-[ioe].+", arg):
                index += 1
                continue
            if wrapper == "nice" and (
                re.fullmatch(r"-\d+", arg) or arg.startswith("--adjustment=")
            ):
                index += 1
                continue
            if arg.startswith("-"):
                index += 1
                continue
            break
        args = rest[index:]
    return args


def _flag_present(args: tuple[str, ...], flag: str) -> bool:
    if flag in args:
        return True
    if flag.startswith("--"):
        return any(arg.startswith(flag + "=") for arg in args)
    if len(flag) == 2 and flag.startswith("-"):
        return any(
            re.fullmatch(r"-[A-Za-z]+", arg) and flag[1] in arg[1:] for arg in args
        )
    return False


def _matches_argv(matcher: dict[str, Any], parsed: ParsedBash) -> bool:
    for simple in parsed.commands:
        simple = _unwrap(simple)
        if not simple:
            continue
        command = Path(simple[0]).name
        if matcher.get("find_delete") and command == "find":
            args = simple[1:]
            if "-delete" in args or any(
                args[index] in ("-exec", "-execdir")
                and index + 1 < len(args)
                and Path(args[index + 1]).name == "rm"
                for index in range(len(args))
            ):
                return True
        if command not in matcher.get("commands", [matcher.get("command")]):
            continue
        args = simple[1:]
        if matcher.get("subcommand") and matcher["subcommand"] not in args:
            continue
        has_force_refspec = matcher.get("force_refspec") and any(
            arg.startswith("+") for arg in args
        )
        if (
            matcher.get("flags")
            and not has_force_refspec
            and not any(_flag_present(args, flag) for flag in matcher["flags"])
        ):
            continue
        sequence = matcher.get("sequence")
        if sequence and not any(
            tuple(args[i : i + len(sequence)]) == tuple(sequence)
            for i in range(len(args))
        ):
            continue
        return True
    return False


def _matches_path(
    tool_name: str,
    tool_input: dict[str, Any],
    matcher: dict[str, Any],
    parsed: ParsedBash | None,
) -> bool:
    if tool_name == "PowerShell":
        paths = [
            item.path for item in extract_write_destinations(tool_name, tool_input)
        ]
    elif tool_name == "apply_patch":
        patch = tool_input.get("command", "")
        paths = re.findall(
            r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", patch, re.MULTILINE
        )
    elif tool_name == "Bash":
        paths = []
        if parsed:
            for simple in parsed.commands:
                paths.extend(
                    simple[position + 1]
                    for position, token in enumerate(simple[:-1])
                    if token in WRITE_REDIRECTS
                )
                simple = _unwrap(simple)
                if not simple:
                    continue
                command = Path(simple[0]).name
                if command in ("tee", "touch") or (
                    command == "sed" and any(arg.startswith("-i") for arg in simple[1:])
                ):
                    paths.extend(simple[1:])
                if command in ("mv", "cp", "install"):
                    paths.extend(_copy_destinations(simple[1:]))
                if command == "ln":
                    args = simple[1:]
                    paths.extend(
                        arg[2:] for arg in args if arg.startswith("-t") and len(arg) > 2
                    )
                    paths.extend(
                        args[index + 1]
                        for index, arg in enumerate(args[:-1])
                        if arg == "-t"
                    )
                    if args and not any(
                        arg == "-t" or arg.startswith("-t") for arg in args
                    ):
                        paths.append(args[-1])
                if command == "rsync" and len(simple) > 1:
                    paths.append(simple[-1])
                if command == "dd":
                    paths.extend(arg[3:] for arg in simple[1:] if arg.startswith("of="))
                if command == "tar" and any(
                    arg == "--extract"
                    or (arg.startswith("-") and "x" in arg)
                    or (index == 1 and "x" in arg and not arg.startswith("-"))
                    for index, arg in enumerate(simple[1:], 1)
                ):
                    args = simple[1:]
                    paths.extend(
                        args[index + 1]
                        for index, arg in enumerate(args[:-1])
                        if arg in ("-C", "--directory")
                    )
                    paths.extend(
                        arg.split("=", 1)[1]
                        for arg in args
                        if arg.startswith("--directory=")
                    )
                if command == "unzip":
                    args = simple[1:]
                    paths.extend(
                        args[index + 1]
                        for index, arg in enumerate(args[:-1])
                        if arg == "-d"
                    )
                    paths.extend(
                        arg[2:] for arg in args if arg.startswith("-d") and len(arg) > 2
                    )
    else:
        paths = [
            tool_input.get(key, "") for key in ("file_path", "path", "notebook_path")
        ]
    root = tool_input.get("cwd") or os.environ.get("FBK_LANE_ROOT") or Path.cwd()
    return any(isinstance(path, str) and _protected_path(path, root) for path in paths)


def _matches(
    rule: dict[str, Any],
    tool_name: str,
    tool_input: dict[str, Any],
    parsed: ParsedBash | None,
) -> bool:
    matcher = rule["matcher"]
    kind = matcher["kind"]
    if kind == "argv":
        return bool(parsed and _matches_argv(matcher, parsed))
    if kind == "overwrite":
        return bool(
            parsed
            and any(
                (simple := _unwrap(part))
                and (
                    Path(simple[0]).name in ("truncate", "shred")
                    or Path(simple[0]).name.startswith("mkfs")
                    or (
                        Path(simple[0]).name == "dd"
                        and any(arg.startswith("of=") for arg in simple[1:])
                    )
                )
                for part in parsed.commands
            )
        )
    if kind == "pipeline":
        return bool(
            parsed
            and any(
                (source := _unwrap(left))
                and (target := _unwrap(right))
                and Path(source[0]).name in matcher["sources"]
                and Path(target[0]).name in matcher["targets"]
                for left, right in parsed.pipelines
            )
        )
    if kind == "path":
        return _matches_path(tool_name, tool_input, matcher, parsed)
    if kind == "bypass":
        value = matcher["value"]
        if tool_name in ("Bash", "PowerShell") and parsed:
            return any(
                any(
                    arg == value
                    or arg.startswith(value + "=")
                    or (value == "yolo" and arg.endswith("=yolo"))
                    or (
                        value == "approval_policy=never"
                        and arg == "--approval_policy=never"
                    )
                    for arg in simple
                )
                for simple in parsed.commands
            )
        return value in str(tool_input.get("command", ""))
    return False


def _matches_destination_rule(
    rule: dict[str, Any],
    destinations: tuple[WriteDestination, ...],
    policy: Policy,
    mode: str,
) -> bool:
    kind = rule["matcher"]["kind"]
    lane_value = os.environ.get("FBK_LANE_ROOT")
    lane_root = Path(lane_value).resolve() if lane_value else None
    for destination in destinations:
        path = destination.path
        if kind == "outside-root" and lane_root is None:
            if mode == "unattended":
                return True
            continue
        # $null is a PowerShell expression, never a device for file tools.
        # The PowerShell extractor has already mapped that expression to a sink.
        if is_sink(path) and path.lower() != "$null":
            continue
        target = resolve_write_path(path, destination.cwd)
        if target is None:
            return True
        if kind == "outside-root":
            if any(
                target == allowed or target.is_relative_to(allowed)
                for value in policy.allowed_write_roots
                if not is_sink(value, windows=True)
                for allowed in (Path(value).resolve(),)
            ):
                continue
            if not target.is_relative_to(lane_root):
                return True
        if kind == "file-class":
            bases = [lane_root or destination.cwd]
            for base in bases:
                if base is None or not target.is_relative_to(base):
                    continue
                relative = target.relative_to(base).as_posix()
                if any(
                    fnmatch.fnmatchcase(
                        target.name if "/" not in glob else relative, glob
                    )
                    for glob in rule["matcher"]["globs"]
                ):
                    return True
    return False


def decide(
    tool_name: str,
    tool_input: dict[str, Any],
    policy: Policy | tuple[dict[str, Any], ...],
    mode: str,
) -> Verdict:
    """Return one deterministic verdict, preferring any hard deny."""
    if mode not in ("attended", "unattended"):
        raise ValueError(f"invalid lane mode: {mode}")
    if not isinstance(tool_input, dict):
        return Verdict(
            "ask" if mode == "attended" else "deny",
            "invalid-input",
            "tool_input must be an object.",
            AMBIGUOUS_ALTERNATIVE,
        )
    if (
        mode == "attended"
        and not tool_input.get("cwd")
        and not os.environ.get("FBK_LANE_ROOT")
    ):
        tool_input = {**tool_input, "cwd": str(Path.cwd())}
    parsed = (
        parse_powershell(tool_input.get("command"))
        if tool_name == "PowerShell"
        else parse_bash(tool_input.get("command", "")) if tool_name == "Bash" else None
    )
    destinations = extract_write_destinations(tool_name, tool_input)
    matched = [
        rule
        for rule in policy
        if ("Bash" if tool_name == "PowerShell" else tool_name) in rule["tools"]
        and (
            _matches_destination_rule(rule, destinations, policy, mode)
            if isinstance(policy, Policy)
            and rule["matcher"]["kind"] in ("outside-root", "file-class")
            else _matches(rule, tool_name, tool_input, parsed)
        )
    ]
    bypass = next(
        (rule for rule in matched if rule["matcher"]["kind"] == "bypass"), None
    )
    if bypass:
        return Verdict("deny", bypass["id"], bypass["reason"], bypass["alternative"])
    if matched:
        rule = matched[0]
        return Verdict(
            "deny" if mode == "unattended" else "ask",
            rule["id"],
            rule["reason"],
            rule["alternative"],
        )
    inline = bool(
        parsed
        and any(
            (simple := _unwrap(part))
            and Path(simple[0]).name in INLINE_INTERPRETERS
            and any(arg in ("-c", "-e", "-", "<<") for arg in simple[1:])
            for part in parsed.commands
        )
    )
    if (
        parsed
        and (parsed.ambiguous or inline)
        and not (inline and mode == "attended" and not parsed.ambiguous)
    ):
        return Verdict(
            "deny" if mode == "unattended" else "ask",
            "ambiguous-powershell" if tool_name == "PowerShell" else "ambiguous-bash",
            AMBIGUOUS_REASON,
            AMBIGUOUS_ALTERNATIVE,
        )
    if mode == "unattended" and tool_name in ("Bash", "PowerShell"):
        denial = unattended_denial(tool_name, parsed, tool_input)
        if denial:
            return Verdict(
                "deny",
                "unattended-allowlist",
                f"Unattended allowlist: {denial}.",
                ALTERNATIVE,
            )
    return Verdict("allow")


def record_request(
    verdict: Verdict, tool_input: dict[str, Any], root: str | Path
) -> bool:
    """Record a redacted approval request; errors never change the verdict."""
    try:
        directory = Path(root) / ".frankenbrain/approval-requests"
        directory.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(
            json.dumps(tool_input, sort_keys=True).encode()
        ).hexdigest()[:12]
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = directory / f"{stamp}-{digest}.json"
        data = {
            "rule_id": verdict.rule_id,
            "reason": verdict.reason,
            "alternative": verdict.alternative,
            "tool_input": "[REDACTED]",
        }
        path.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")
        return True
    except (OSError, TypeError, ValueError) as exc:
        print(f"hardstop: could not record approval request: {exc}", file=sys.stderr)
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--harness", choices=("claude", "codex"), required=True)
    args = parser.parse_args(argv)
    payload: dict[str, Any] = {}
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("payload must be an object")
        if not isinstance(payload.get("tool_name"), str) or not isinstance(
            payload.get("tool_input"), dict
        ):
            raise ValueError("payload requires tool_name and tool_input")
        mode = os.environ.get("FBK_LANE_MODE", "attended")
        verdict = decide(
            payload.get("tool_name", ""),
            payload["tool_input"]
            | ({"cwd": payload["cwd"]} if "cwd" in payload else {}),
            load_policy(POLICY_PATH),
            mode,
        )
    except (json.JSONDecodeError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"hardstop: {exc}", file=sys.stderr)
        mode = os.environ.get("FBK_LANE_MODE", "attended")
        verdict = Verdict(
            "ask" if mode == "attended" else "deny",
            "invalid-payload",
            f"Invalid payload or policy: {exc}",
            AMBIGUOUS_ALTERNATIVE,
        )
    if verdict.action == "allow":
        return 0
    perm_mode = payload.get("permission_mode") if isinstance(payload, dict) else None
    force_deny = args.harness == "codex" or perm_mode in (
        "bypassPermissions",
        "dontAsk",
    )
    action = "deny" if force_deny else verdict.action
    if action == "deny":
        record_request(
            verdict,
            payload.get("tool_input", {}) if isinstance(payload, dict) else {},
            CORE_ROOT,
        )
    reason = f"{verdict.reason} Alternative: {verdict.alternative}"
    if args.harness == "claude":
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": action,
                "permissionDecisionReason": reason,
            }
        }
    else:
        output = {"permissionDecision": action, "permissionDecisionReason": reason}
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
