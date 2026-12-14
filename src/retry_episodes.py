"""Find *episodes* of blocked iteration: repeated failure on one operation.

``backlog.md`` B7. The cost this measures is the one that actually hurt on
2026-08-04 -- roughly seven and a half minutes and several retries for a single
file write that eventually succeeded. Each mechanism involved was individually
defensible; nothing observed the aggregate.

**The unit is an episode, not a session, and that was learned the hard way.**
A first design counted errored tool calls per session. The discovery pass showed
why that is useless: the worst session by error count spans **31 hours** and 10,698
records. A long session is not a stuck one. Session wall-clock is equally
meaningless here -- those spans include sleep. What hurts is *attempts and minutes
spent on one thing*, so that is what this counts.

**The signal was observed, not assumed** (repo ``SOUL.md`` #10). Interceptions are
recorded as ``is_error: true`` on a ``tool_result``, with content beginning
``[Fact-Forcing Gate]``. But that same flag also covers ordinary shell failure
(``Exit code 127``) and timeouts (``Command timed out after 2m 0s``), so **one
boolean covers three different problems** and they are classified apart here. Only
gate interceptions are a workflow cost; a failing command is just a failing command.

What this deliberately does **not** do: call an episode "stuck". Whether a retry
loop was wasteful is a judgement, and the transcript does not record judgement --
the lesson from ``skill_attribution``, which read a real field as if it carried a
verdict it did not carry. This reports attempts, minutes and kinds. The reader
decides.

.. warning::

   **A gate interception is not necessarily a defect, and this module cannot tell.**
   Traced 2026-08-05: most of them come from ECC's ``gateguard``, a deliberate
   three-stage gate -- DENY the first attempt, FORCE specific facts, ALLOW the
   retry -- whose routine ``Bash`` form fires *once per session by design*. The
   retry counted here as friction **is the third stage of that design**, and its
   author reports a +2.25 quality improvement (self-reported, not independently
   verified).

   So a high refusal count can mean a guardrail is working, not that it is
   misconfigured. **This instrument counts a cost and is structurally blind to the
   benefit it buys** -- which means reading its output alone will always argue for
   removing whatever it counts. Pair it with the reason the gate exists before
   concluding anything.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

try:
    from src.usage_report import _iter_json_lines
except ImportError:  # pragma: no cover - direct-invocation fallback
    from usage_report import _iter_json_lines  # type: ignore[no-redef]

#: Consecutive failures further apart than this are different episodes. Ten
#: minutes is a starting point, not a finding -- the 2026-08-04 case was ~7m25s
#: end to end, so the window must comfortably exceed it without swallowing
#: unrelated failures an hour later. Tunable; report states the value used.
DEFAULT_GAP = timedelta(minutes=10)

GATE = "gate-interception"
DENIED = "permission-denied"
HOOK_DENIED = "hook-denied"
TIMEOUT = "timeout"
EXIT = "nonzero-exit"
OTHER = "other"

#: Kinds that are a *workflow* cost rather than an ordinary failure. A command
#: that exits non-zero is just a command that failed; a gate, a classifier
#: denial or a hook that returns a deny decision is the harness stopping work
#: it would otherwise have done.
WORKFLOW_KINDS = (GATE, DENIED, HOOK_DENIED)


def classify(content: object) -> str:
    """Name the kind of failure from the tool_result content.

    Substrings observed in real transcripts, not invented. ``DENIED`` was added
    2026-08-05 after the first real run: five failures in one episode were sitting
    in ``other`` and turned out to be
    ``"Permission for this action was denied by the Claude Code auto mode
    classifier. Reason: [Merge Without Review]"`` -- a guardrail refusal, which is
    the same category of cost as a gate interception and was invisible while
    lumped with everything unrecognised. **This is why ``other`` must stay a
    named bucket and not a silent default.**

    ``HOOK_DENIED`` was added 2026-09-13 (T13): a hook that *runs* and returns a
    deny decision is surfaced by the harness as ``PreToolUse:Bash hook error:
    [...]: BLOCKED: ...``. That is a gate, not a broken hook -- the wrapper
    resolved ``CLAUDE_PLUGIN_ROOT`` fine and the inner hook blocked the command.
    A hook that *throws* (Node ``SyntaxError``/``Cannot find module``) is a
    different thing and stays in ``other``: it fails without forcing any facts.
    """
    text = _content_text(content)
    if "Fact-Forcing Gate" in text:
        return GATE
    if "denied by the Claude Code auto mode classifier" in text:
        return DENIED
    if "hook error" in text.lower() and "BLOCKED:" in text:
        return HOOK_DENIED
    if "timed out" in text.lower():
        return TIMEOUT
    if "Exit code" in text:
        return EXIT
    return OTHER


def _content_text(content: object) -> str:
    """Flatten tool_result content, which is a string or a list of blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                parts.append(str(b.get("text", "")))
            elif isinstance(b, str):
                parts.append(b)
        return " ".join(parts)
    return ""


_SIG_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\d{4}-\d{2}-\d{2}[t ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?z?"), "<ts>"),
    (re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b"), "<ts>"),
    (re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b"), "<id>"),
    (
        re.compile(r"(?:[a-z]:[\\/]|~?[\\/]|\.{1,2}[\\/])?(?:[\w.\-]+[\\/])+[\w.\-]*"),
        "<path>",
    ),
    (re.compile(r"\b(?=\w*\d)\w{7,}\b"), "<id>"),  # hashes, tool ids, hex
    (re.compile(r"(?<![\w.])\d+(?:\.\d+)*"), "<n>"),
)
_SIG_MAX = 100


def failure_signature(text: str) -> str:
    """Stable signature of a failure text: same shape, same signature.

    Drops what varies between recurrences of one failure -- timestamps, ids and
    hashes, paths, numbers -- and collapses case and whitespace. Pure and
    deterministic (stdlib only). Texts that differ in words keep different
    signatures ("permission denied" vs "timed out").
    """
    out = text.lower()
    for pattern, token in _SIG_RULES:
        out = pattern.sub(token, out)
    return " ".join(out.split())[:_SIG_MAX]


@dataclass
class Failure:
    when: datetime | None
    kind: str
    tool: str
    excerpt: str
    signature: str = ""


@dataclass
class Episode:
    """A burst of failures close together in time, within one session."""

    session: str
    failures: list[Failure] = field(default_factory=list)
    #: Timestamp of the first *successful* tool_result after the last failure.
    #: The episode's real cost runs until the operation completed, not until it
    #: last failed.
    resolved_at: datetime | None = None

    @property
    def attempts(self) -> int:
        return len(self.failures)

    @property
    def started(self) -> datetime | None:
        return self.failures[0].when if self.failures else None

    @property
    def minutes(self) -> float | None:
        """Elapsed minutes, or ``None`` when the timestamps cannot support one.

        **Returns ``None`` rather than a negative number.** The first real run
        produced ``-328.8`` minutes: transcripts are not guaranteed to be in
        chronological order — session resumption and compaction reinsert records
        — so a later record can carry an earlier timestamp. Every test fixture
        here was monotonic, which is why the suite did not catch it.

        A negative duration is not a small error; it is a signal that the two
        timestamps are not comparable, and reporting it as a number invites
        arithmetic on nonsense.
        """
        start = self.started
        end = self.resolved_at or (self.failures[-1].when if self.failures else None)
        if start is None or end is None:
            return None
        elapsed = (end - start).total_seconds() / 60
        return None if elapsed < 0 else elapsed

    def workflow_cost(self) -> int:
        """Failures that were the harness stopping work, not work failing."""
        return sum(n for k, n in self.kinds().items() if k in WORKFLOW_KINDS)

    def kinds(self) -> Counter[str]:
        return Counter(f.kind for f in self.failures)

    def tools(self) -> Counter[str]:
        return Counter(f.tool for f in self.failures)


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _blocks(rec: dict):
    message = rec.get("message")
    content = (message.get("content") if isinstance(message, dict) else None) or (
        rec.get("content")
    )
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict):
                yield b


def scan_file(path: Path, *, gap: timedelta = DEFAULT_GAP) -> list[Episode]:
    """Return episodes in one transcript, in order."""
    records, _bad = _iter_json_lines(path)
    tool_names: dict[str, str] = {}
    episodes: list[Episode] = []
    current: Episode | None = None

    for rec in records:
        when = _parse_ts(rec.get("timestamp"))
        for b in _blocks(rec):
            btype = b.get("type")
            if btype == "tool_use":
                tid = b.get("id")
                if isinstance(tid, str):
                    tool_names[tid] = str(b.get("name"))
                continue
            if btype != "tool_result":
                continue

            tool = tool_names.get(str(b.get("tool_use_id")), "?")

            if not b.get("is_error"):
                # First success after failures closes the episode and dates it.
                if current is not None and current.resolved_at is None:
                    current.resolved_at = when
                continue

            failure = Failure(
                when=when,
                kind=classify(b.get("content")),
                tool=tool,
                excerpt=_content_text(b.get("content"))[:120].replace("\n", " "),
                signature=failure_signature(_content_text(b.get("content"))),
            )

            same_episode = (
                current is not None
                and current.failures
                and when is not None
                and current.failures[-1].when is not None
                and when - current.failures[-1].when <= gap
            )
            if not same_episode:
                current = Episode(session=path.stem)
                episodes.append(current)
            assert current is not None
            current.failures.append(failure)
            current.resolved_at = None

    return episodes


def scan_transcripts(root: Path, *, gap: timedelta = DEFAULT_GAP) -> list[Episode]:
    """Every episode under *root*, worst first. Subagent logs are skipped."""
    if not root.is_dir():
        return []
    out: list[Episode] = []
    for path in sorted(root.rglob("*.jsonl")):
        if "subagents" in path.parts:
            continue
        out.extend(scan_file(path, gap=gap))
    return sorted(out, key=lambda e: (-e.attempts, -(e.minutes or 0)))


@dataclass
class FailureGroup:
    signature: str
    count: int
    sessions: list[str]


def group_by_signature(items: list[tuple[str, str]]) -> tuple[list[FailureGroup], int]:
    """Group ``(session, text)`` pairs by failure signature.

    Returns the groups -- most sessions first, then most occurrences, then
    signature, so the order is deterministic -- and how many items had no
    analysable text (empty signature) and were left out.
    """
    counts: Counter[str] = Counter()
    sessions: dict[str, set[str]] = {}
    unanalysable = 0
    for session, text in items:
        sig = failure_signature(text)
        if not sig:
            unanalysable += 1
            continue
        counts[sig] += 1
        sessions.setdefault(sig, set()).add(session)
    groups = [FailureGroup(sig, n, sorted(sessions[sig])) for sig, n in counts.items()]
    groups.sort(key=lambda g: (-len(g.sessions), -g.count, g.signature))
    return groups, unanalysable


def render_groups(
    groups: list[FailureGroup], unanalysable: int = 0, *, top: int = 12
) -> str:
    recurring = [g for g in groups if g.count > 1]
    lines = [
        f"{len(groups)} failure signature(s); {len(recurring)} recur. "
        f"{unanalysable} record(s) had no analysable text."
    ]
    for g in recurring[:top]:
        lines.append(f"  {g.count}x in {len(g.sessions)} session(s): {g.signature}")
    return "\n".join(lines)


def render(
    episodes: list[Episode], *, gap: timedelta = DEFAULT_GAP, top: int = 12
) -> str:
    lines = [
        f"{len(episodes)} episode(s) of repeated failure "
        f"(gap threshold {gap.total_seconds() / 60:.0f} min).",
        "",
    ]
    if not episodes:
        lines.append(
            "None found. That is NOT evidence that no session ever got stuck -- "
            "it is equally consistent with failures being recorded some other way "
            "in your version. Confirm one errored tool_result by hand first."
        )
        return "\n".join(lines)

    multi = [e for e in episodes if e.attempts > 1]
    workflow = [e for e in episodes if e.workflow_cost()]
    undated = [e for e in episodes if e.minutes is None]
    lines.append(
        f"With more than one attempt: {len(multi)}.  "
        f"Involving a harness refusal (gate or classifier denial): {len(workflow)}."
    )
    if undated:
        lines.append(
            f"Duration unavailable for {len(undated)}: transcripts are not always "
            "in chronological order (resumption, compaction), so those spans are "
            "reported as '?' rather than as a negative number."
        )
    lines.append("")
    lines.append(f"{'session':<14} {'att':>4} {'mins':>7}  kinds / tools")
    for e in episodes[:top]:
        mins = f"{e.minutes:7.1f}" if e.minutes is not None else "      ?"
        kinds = ",".join(f"{k}x{n}" for k, n in e.kinds().most_common())
        tools = ",".join(f"{t}x{n}" for t, n in e.tools().most_common(3))
        lines.append(f"{e.session[:12]:<14} {e.attempts:>4} {mins}  {kinds} | {tools}")
        if e.failures:
            lines.append(f"{'':<14} {'':>4} {'':>7}  > {e.failures[0].excerpt}")

    lines.append("")
    lines.append(
        "'att' is failed attempts before the operation completed; 'mins' runs from "
        "the first failure to the first success after it."
    )
    lines.append(
        "This does NOT say an episode was wasteful. A failing command is a failing "
        "command; only gate-interception is a workflow cost. The transcript records "
        "no judgement and neither does this report."
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Find episodes of repeated failure on one operation (B7)."
    )
    p.add_argument("--transcripts", type=Path, required=True)
    p.add_argument(
        "--gap-minutes",
        type=float,
        default=DEFAULT_GAP.total_seconds() / 60,
        help="Failures further apart than this start a new episode.",
    )
    p.add_argument("--top", type=int, default=12)
    p.add_argument(
        "--session",
        default=None,
        help=(
            "Show only episodes whose session id starts with this. Needed to "
            "check a specific labelled case, which the top-N view will hide "
            "whenever the labelled episode is not among the worst."
        ),
    )
    p.add_argument(
        "--group",
        action="store_true",
        help=(
            "Group failures (and learning-capture inbox candidates) by failure "
            "signature across sessions: 'this recurs N times in M sessions'."
        ),
    )
    return p


def _inbox_items() -> list[tuple[str, str]]:
    try:
        from src.learning_capture import read_inbox
    except ImportError:  # pragma: no cover - direct-invocation fallback
        from learning_capture import read_inbox  # type: ignore[no-redef]
    return [
        (str(e.get("session_id") or "?"), str(e.get("regla") or e.get("cita") or ""))
        for e in read_inbox()
    ]


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    if not args.transcripts.is_dir():
        print(f"No such directory: {args.transcripts}", file=sys.stderr)
        sys.exit(1)
    gap = timedelta(minutes=args.gap_minutes)
    episodes = scan_transcripts(args.transcripts, gap=gap)
    if args.session:
        episodes = [e for e in episodes if e.session.startswith(args.session)]
    if args.group:
        items = [(e.session, f.signature) for e in episodes for f in e.failures]
        items += _inbox_items()
        print(render_groups(*group_by_signature(items), top=args.top))
        return
    print(render(episodes, gap=gap, top=args.top))


if __name__ == "__main__":
    main()
