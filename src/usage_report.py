"""Answer "which skills are actually used, and how often?" from real data.

Two sources, because they answer different halves of the question:

``usage.jsonl``
    What this project records. Only holds events from the moment the
    ``PostToolUse`` hook was wired -- forward-looking by construction.
``Claude Code session transcripts``
    ``~/.claude/projects/**/*.jsonl``. Written by the harness regardless of this
    project, so they carry history that predates the hook. This is what makes
    "measure before deciding" possible today instead of in a month.

Written for repo ``SOUL.md`` open question #5: ~52 ECC skills are installed and
unmanaged, and the council that argued port/delete/disclaim was doing it without
data on which of them anyone has ever invoked.

Counting is deliberately dumb and deterministic (P5). It reports what it found
and how many lines it could not parse -- a usage report that silently drops
malformed records would understate use and look authoritative doing it.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from src.telemetry import is_canonical_event

SKILL_TOOL_NAME = "Skill"

#: Below this many files a process pool costs more in startup than it saves.
#: Measured crossover on the reference box (16 cores, ~5.6MB/file): sequential
#: wins at 4 files (0.045s vs 0.061s), the pool wins from 8 up (0.091 vs 0.067)
#: and the gap only widens with corpus size -- hence 8, not a formula off nproc.
POOL_MIN_FILES = 8

#: Agents are dispatched through their own tool, not the Skill tool, so counting
#: skill fires says nothing about agent use. Added 2026-08-04 after 48 ECC agents
#: were found installed and three collided with vault agent names -- a decision
#: about which name wins should not be made with zero data on either side.
#:
#: **The tool is named ``Agent``.** It was written as ``Task`` on 2026-08-04 and
#: that name does not exist in this harness, so ``--agents`` reported a confident
#: zero for a tool it could never have found. Corrected 2026-08-05 against a real
#: transcript: 10 ``Agent`` blocks, 10 ``subagent_type`` values, 10
#: ``subagents/agent-*.jsonl`` files -- three counts that agree.
#:
#: ``Task`` is kept as a fallback because it was the name in earlier Claude Code
#: versions and the transcript format is the harness's to change. Note the
#: harness also ships ``TaskCreate``/``TaskUpdate``/``TaskList`` for todos; those
#: are distinct names and do not match this exact-equality check.
AGENT_TOOL_NAMES = ("Agent", "Task")
_AGENT_KEYS = ("subagent_type", "agent", "agent_type", "subagent")


@dataclass
class ScanResult:
    """Counts plus what could not be read. Both matter."""

    counts: dict[str, int] = field(default_factory=dict)
    unparsable_lines: int = 0
    unrecognised_shapes: int = 0
    files_scanned: int = 0
    #: Dispatch calls carrying no recognised agent key -- the default
    #: general-purpose agent. Counted separately because it is *part* of what
    #: makes a zero interpretable: "no agent was ever named" and "the parser
    #: never matched anything" look identical without it. Not sufficient on its
    #: own -- if the tool name is wrong, this is zero too, which is exactly how
    #: the 2026-08-04 report managed to be legible and wrong at once.
    unnamed_dispatches: int = 0
    #: Transcript sessions seen while scanning, keyed by session id (= transcript
    #: file stem). Lets a usage-log merge drop fires whose session is already
    #: counted instead of double-counting them.
    session_ids: set[str] = field(default_factory=set)

    def merge(self, other: "ScanResult") -> "ScanResult":
        merged = ScanResult(
            counts=dict(self.counts),
            unparsable_lines=self.unparsable_lines + other.unparsable_lines,
            unrecognised_shapes=self.unrecognised_shapes + other.unrecognised_shapes,
            files_scanned=self.files_scanned + other.files_scanned,
            unnamed_dispatches=self.unnamed_dispatches + other.unnamed_dispatches,
            session_ids=self.session_ids | other.session_ids,
        )
        for name, n in other.counts.items():
            merged.counts[name] = merged.counts.get(name, 0) + n
        return merged

    def ranked(self) -> list[tuple[str, int]]:
        """Most-used first; ties broken alphabetically for stable output."""
        return sorted(self.counts.items(), key=lambda kv: (-kv[1], kv[0]))


def _iter_json_lines(
    path: Path, *, require: tuple[str, ...] = ()
) -> tuple[list[dict], int]:
    """Return parsed dict lines and the count of lines that failed to parse.

    ``require`` lists substrings every candidate line must contain before it is
    parsed at all -- a cheap prefilter for callers whose records carry a
    recognisable marker (a Skill fire necessarily contains ``"Skill"``, any
    dispatch contains ``"tool_use"``). A line skipped here is not an unparsable
    line: it cannot hold such a record by construction.

    Lines are read and filtered as raw bytes, so the corpus is never decoded as
    a whole; only candidate lines reach ``json.loads``, which decodes them
    itself. A candidate line with undecodable bytes counts as unparsable.
    """
    markers = tuple(marker.encode("utf-8") for marker in require)
    records: list[dict] = []
    bad = 0
    with path.open("rb") as fh:
        for raw in fh:
            if not raw.strip():
                continue
            if any(marker not in raw for marker in markers):
                continue
            try:
                obj = json.loads(raw)
            except (json.JSONDecodeError, UnicodeDecodeError):
                bad += 1
                continue
            if isinstance(obj, dict):
                records.append(obj)
            else:
                bad += 1
    return records, bad


def _fire_fields(rec: dict) -> tuple[object, object]:
    """Return ``(skill_name, session_id)`` from one ``usage.jsonl`` record.

    The file carries two shapes and readers must accept both for as long as
    legacy lines exist in it: canonical U4 fires (skill inside ``payload``,
    written by :mod:`src.skill_usage_hook` since 2026-08-24) detected via
    :func:`src.telemetry.is_canonical_event` -- one definition of the contract,
    not a re-implementation -- and the legacy flat entries. Raw values come
    back; callers decide what counts.
    """
    if is_canonical_event(rec):
        payload = rec.get("payload")
        skill = payload.get("skill") if isinstance(payload, dict) else None
        return skill, rec.get("session_id")
    return rec.get("skill"), rec.get("session_id")


def scan_usage_log(path: Path) -> ScanResult:
    """Count skill names in this project's own ``usage.jsonl``."""
    result = ScanResult()
    if not path.is_file():
        return result
    result.files_scanned = 1
    records, result.unparsable_lines = _iter_json_lines(path)
    for rec in records:
        name, _ = _fire_fields(rec)
        if isinstance(name, str) and name:
            result.counts[name] = result.counts.get(name, 0) + 1
        else:
            result.unrecognised_shapes += 1
    return result


def scan_usage_log_outside_sessions(
    path: Path, covered: set[str]
) -> tuple[ScanResult, int]:
    """Aggregate ``usage.jsonl`` fires whose session is *not* already counted.

    A fire carrying a ``session_id`` in *covered* was already counted from that
    session's transcript; adding it again would double-count the same event.
    Entries without a session id cannot be proven covered and stay additive.
    Returns the uncovered aggregate and how many fires were dropped.
    """
    result = ScanResult()
    if not path.is_file():
        return result, 0
    result.files_scanned = 1
    records, result.unparsable_lines = _iter_json_lines(path)
    dropped = 0
    for rec in records:
        _, session_id = _fire_fields(rec)
        if isinstance(session_id, str) and session_id in covered:
            dropped += 1
            continue
        name, _ = _fire_fields(rec)
        if isinstance(name, str) and name:
            result.counts[name] = result.counts.get(name, 0) + 1
        else:
            result.unrecognised_shapes += 1
    return result, dropped


def _tool_uses(record: dict, tool_name: str | tuple[str, ...]) -> list[object]:
    """Return the ``input`` of every ``tool_use`` block for *tool_name*.

    Accepts several names, because the tool that dispatches subagents has been
    called more than one thing across harness versions and guessing wrong is
    silent (see ``AGENT_TOOL_NAMES``).

    Claude Code transcripts nest the assistant turn under ``message.content``,
    a list of blocks. Both the nested and flattened shapes are accepted, because
    the transcript format is the harness's to change and this should degrade
    rather than break.
    """
    names = (tool_name,) if isinstance(tool_name, str) else tool_name
    message = record.get("message")
    content = (message.get("content") if isinstance(message, dict) else None) or (
        record.get("content")
    )
    if not isinstance(content, list):
        return []
    return [
        b.get("input")
        for b in content
        if isinstance(b, dict)
        and b.get("type") == "tool_use"
        and b.get("name") in names
    ]


def _name_from_input(block_input: object, keys: tuple[str, ...]) -> str | None:
    if isinstance(block_input, str) and block_input.strip():
        return block_input.strip()
    if isinstance(block_input, dict):
        for key in keys:
            value = block_input.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def skill_names_in_transcript_record(record: dict) -> list[str]:
    """Return skill names invoked in one transcript record."""
    keys = ("skill", "name", "skill_name", "command")
    names = [_name_from_input(i, keys) for i in _tool_uses(record, SKILL_TOOL_NAME)]
    return [n for n in names if n]


def agent_names_in_transcript_record(record: dict) -> list[str]:
    """Return agent names dispatched in one transcript record.

    Agents go through the ``Agent`` tool with a ``subagent_type``. A dispatch
    with no recognisable agent key is *not* counted -- the general-purpose
    agent is the default and counting it as a named agent would inflate every
    total with work no agent definition did.
    """
    names = [
        _name_from_input(i, _AGENT_KEYS) for i in _tool_uses(record, AGENT_TOOL_NAMES)
    ]
    return [n for n in names if n]


def _scan_one_transcript(
    path: Path,
    require: tuple[str, ...],
    extract: Callable[[dict], list[str]],
    agents: bool,
) -> ScanResult:
    """Scan one transcript file. Module-level so a process pool can pickle it."""
    result = ScanResult()
    result.files_scanned = 1
    result.session_ids = {path.stem}
    records, result.unparsable_lines = _iter_json_lines(path, require=require)
    for rec in records:
        for name in extract(rec):
            result.counts[name] = result.counts.get(name, 0) + 1
        if agents:
            result.unnamed_dispatches += sum(
                _name_from_input(i, _AGENT_KEYS) is None
                for i in _tool_uses(rec, AGENT_TOOL_NAMES)
            )
    return result


def scan_transcripts(
    root: Path, *, agents: bool = False, parallel: bool | None = None
) -> ScanResult:
    """Count invocations across every ``.jsonl`` under *root*.

    Skills by default; pass ``agents=True`` to count ``Agent`` dispatches instead.
    They are counted separately rather than merged: a skill and an agent with the
    same name are different things, and one total would hide that.

    Files are scanned one task per file and combined with the additive
    :meth:`ScanResult.merge`, so results do not depend on completion order.
    ``parallel`` picks the strategy: ``True`` forces the process pool,
    ``False`` scans every file in-process, and ``None`` (default) decides by
    corpus size -- a pool only pays off once there are enough files to amortise
    its startup.
    """
    extract = (
        agent_names_in_transcript_record if agents else skill_names_in_transcript_record
    )
    # Every counted record carries these literals, so everything else in the
    # corpus (text deltas, thinking blocks, results) skips parsing entirely.
    require: tuple[str, ...] = (
        ('"tool_use"',)
        if agents
        else (
            '"tool_use"',
            '"Skill"',
        )
    )
    result = ScanResult()
    if not root.is_dir():
        return result
    paths = sorted(root.rglob("*.jsonl"))
    if not paths:
        return result
    if parallel is None:
        parallel = len(paths) >= POOL_MIN_FILES
    if parallel:
        with ProcessPoolExecutor() as executor:
            futures = [
                executor.submit(_scan_one_transcript, path, require, extract, agents)
                for path in paths
            ]
            for future in futures:
                result = result.merge(future.result())
    else:
        for path in paths:
            result = result.merge(_scan_one_transcript(path, require, extract, agents))
    return result


def render(
    result: ScanResult, *, installed: set[str] | None = None, agents: bool = False
) -> str:
    """Format the report. When *installed* is given, name what was never used."""
    lines: list[str] = []
    ranked = result.ranked()
    noun = "agent" if agents else "skill"

    lines.append(f"Scanned {result.files_scanned} file(s).")
    if not ranked:
        lines.append(f"No {noun} invocations found.")
        if agents:
            # A zero is only meaningful next to this number -- and next to the
            # tool names it searched for. The 2026-08-04 version printed a
            # confident "Task was never used at all" while searching for a tool
            # this harness does not have, so the one assumption that could
            # invalidate the whole report was the one it did not state.
            tools = "/".join(AGENT_TOOL_NAMES)
            lines.append(
                f"Dispatches with no named agent: {result.unnamed_dispatches}. "
                + (
                    f"{tools} was used, always with the default general-purpose "
                    "agent -- so no named agent definition was ever selected."
                    if result.unnamed_dispatches
                    else f"No {tools} tool_use block was found at all. That means "
                    "either no agent was dispatched, or the dispatch tool has "
                    "another name in this harness -- check before believing it."
                )
            )
    else:
        width = max(len(n) for n, _ in ranked)
        lines.append("")
        lines.append(f"{noun.upper().ljust(width)}  USES")
        for name, n in ranked:
            lines.append(f"{name.ljust(width)}  {n}")

    if installed is not None:
        never = sorted(installed - set(result.counts))
        lines.append("")
        lines.append(f"Never invoked: {len(never)} of {len(installed)} installed")
        for name in never:
            lines.append(f"  {name}")

        # A denominator that silently excludes a supplier is the defect this
        # report has now hit twice. Namespaced invocations (``plugin:skill``)
        # come from an installed plugin; if none of the --installed-dir values
        # explain them, the "of N installed" figure is counting one supplier out
        # of several and looks authoritative doing it.
        unexplained = sorted(
            {n.split(":", 1)[0] for n in result.counts if ":" in n}
            - {n.split(":", 1)[0] for n in installed if ":" in n}
        )
        if unexplained:
            lines.append("")
            lines.append(
                f"WARNING: {len(unexplained)} namespace(s) appear in the counts but "
                "in no --installed-dir, so the denominator above excludes them: "
                + ", ".join(unexplained)
            )
            lines.append(
                "  Pass each supplier's directory with a further --installed-dir, "
                "or read 'of N installed' as 'of N in the directories given'."
            )

    if result.unparsable_lines or result.unrecognised_shapes:
        lines.append("")
        lines.append(
            f"Not counted: {result.unparsable_lines} unparsable line(s), "
            f"{result.unrecognised_shapes} unrecognised record(s). "
            "Counts below are a floor, not a total."
        )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Report which skills have actually been invoked."
    )
    p.add_argument("--log", type=Path, default=None, help="Path to usage.jsonl.")
    p.add_argument(
        "--transcripts",
        type=Path,
        default=None,
        help="Claude Code transcript root, e.g. ~/.claude/projects.",
    )
    p.add_argument(
        "--installed-dir",
        type=Path,
        action="append",
        dest="installed_dirs",
        default=None,
        help=(
            "Directory of installed items, e.g. ~/.claude/skills or "
            "~/.claude/agents, to list never-invoked ones. Repeatable -- there is "
            "usually more than one supplier. Enabled plugins ship their own "
            "skills and agents, and omitting them understates the denominator."
        ),
    )
    p.add_argument(
        "--agents",
        action="store_true",
        help="Count agent dispatches (Agent tool) instead of skill fires.",
    )
    p.add_argument(
        "--parallel",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Scan transcripts in a process pool. Default: auto -- pool only when "
        f"there are at least {POOL_MIN_FILES} files to amortise its startup.",
    )
    return p


def _plugin_namespace(root: Path) -> str | None:
    """Namespace of the plugin shipping *root*, or None for loose skill trees.

    A plugin's skills live at ``<version>/skills`` next to ``<version>/.claude-plugin/
    plugin.json``, whose ``name`` field is exactly the prefix transcripts use
    (``superpowers:test-driven-development``). Anything unreadable degrades to
    bare names rather than inventing a prefix.
    """
    manifest = root.parent / ".claude-plugin" / "plugin.json"
    if not manifest.is_file():
        return None
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    name = data.get("name")
    return name if isinstance(name, str) and name else None


def _installed_names(roots: Path | list[Path], *, agents: bool) -> set[str]:
    """Skills are directories; agents are ``.md`` files. Symlinks count either way.

    Takes several roots because installed items come from several suppliers: the
    loose ``~/.claude/skills`` tree and every enabled plugin's own tree. Counting
    one and calling the result "installed" is how ``54 of 58`` was reported when
    the real figure was ``~227 of ~241``.

    Skills from a plugin tree are prefixed with the plugin's namespace read from
    its ``plugin.json``, matching how transcript counts name them; loose trees
    keep bare names.
    """
    if isinstance(roots, Path):
        roots = [roots]
    names: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        if agents:
            names |= {p.stem for p in root.glob("*.md")}
            continue
        namespace = _plugin_namespace(root)
        for item in root.iterdir():
            if item.is_dir():
                names.add(f"{namespace}:{item.name}" if namespace else item.name)
    return names


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)

    if not args.log and not args.transcripts:
        print("Error: provide --log and/or --transcripts.", file=sys.stderr)
        sys.exit(1)
    if args.agents and args.log:
        print(
            "Error: --log holds skill events only; use --transcripts with --agents.",
            file=sys.stderr,
        )
        sys.exit(1)

    result = ScanResult()
    note: str | None = None
    if args.log and args.transcripts:
        # Both sources see the same fires for any session they share; counting
        # both would double every wired-session invocation. Keep transcript
        # counts and add only log fires whose session has no transcript here.
        tx = scan_transcripts(
            args.transcripts, agents=args.agents, parallel=args.parallel
        )
        uncovered, dropped = scan_usage_log_outside_sessions(args.log, tx.session_ids)
        result = tx.merge(uncovered)
        if dropped:
            note = (
                f"NOTE: dropped {dropped} usage-log fire(s) already counted in "
                "their session transcripts (dedup by session)."
            )
    elif args.log:
        result = result.merge(scan_usage_log(args.log))
    elif args.transcripts:
        result = result.merge(
            scan_transcripts(
                args.transcripts, agents=args.agents, parallel=args.parallel
            )
        )
    if note:
        print(note, file=sys.stderr)

    installed: set[str] | None = None
    dirs = [d for d in (args.installed_dirs or []) if d.is_dir()]
    if dirs:
        installed = _installed_names(dirs, agents=args.agents)

    print(render(result, installed=installed, agents=args.agents))


if __name__ == "__main__":
    main()
