"""How did that session actually go? One command, per session.

Closes the half-loop named in repo ``SOUL.md`` open question #4: *"Nothing consumes
``usage.jsonl``. Capture without a consumer is a half-loop."* Three instruments
already existed -- ``usage_report``, ``skill_attribution``, ``retry_episodes`` --
and answering "how did that session go?" meant running all three and correlating
their output by hand, which nobody was going to do.

**This is not an eval harness.** That is out of scope for v0 (§4), and an eval
harness scores *quality*. This scores nothing. It reports what happened per
session so a human can look at a bad one and ask why, which is the step that has
to come before scoring anything.

What it composes, and what each contributes:

``skill_attribution``
    Which skills were loaded, and for how many turns. **Context occupancy, not
    usefulness** -- the distinction that module was renamed over. A skill can hold
    the window for hundreds of turns and be ignored throughout.
``retry_episodes``
    Bursts of repeated failure on one operation, and how many were the *harness
    refusing work* rather than work failing.
``usage_report``
    Which agents were dispatched.

Deliberately **not** aggregated into a score. Every number here answers a different
question, and a single figure would hide which one is bad -- the failure that made
the keyword evaluator worth retiring.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

try:
    from src.retry_episodes import WORKFLOW_KINDS, Episode, scan_file
    from src.skill_attribution import ATTRIBUTION_KEY
    from src.usage_report import _AGENT_KEYS  # noqa: F401
    from src.usage_report import (
        AGENT_TOOL_NAMES,
        SKILL_TOOL_NAME,
        _iter_json_lines,
        _name_from_input,
        _tool_uses,
    )
except ImportError:  # pragma: no cover - direct-invocation fallback
    from retry_episodes import WORKFLOW_KINDS, Episode, scan_file  # type: ignore
    from skill_attribution import ATTRIBUTION_KEY  # type: ignore
    from usage_report import (  # type: ignore
        AGENT_TOOL_NAMES,
        SKILL_TOOL_NAME,
        _AGENT_KEYS,
        _iter_json_lines,
        _name_from_input,
        _tool_uses,
    )

_SKILL_INPUT_KEYS = ("skill", "name", "skill_name", "command")


@dataclass
class SessionSummary:
    """One transcript, reduced to the numbers a human would ask about."""

    session: str
    started: datetime | None = None
    records: int = 0
    tool_calls: int = 0
    skills_fired: list[str] = field(default_factory=list)
    agents_dispatched: list[str] = field(default_factory=list)
    #: skill -> turns it was loaded for. Occupancy, not usefulness.
    occupancy: dict[str, int] = field(default_factory=dict)
    episodes: list[Episode] = field(default_factory=list)

    @property
    def turns_loaded(self) -> int:
        return sum(self.occupancy.values())

    @property
    def heaviest(self) -> tuple[str, int] | None:
        """The skill holding the most context. Often not the most useful one."""
        if not self.occupancy:
            return None
        return max(self.occupancy.items(), key=lambda kv: kv[1])

    @property
    def refusals(self) -> int:
        """Failures that were the harness stopping work, not work failing."""
        return sum(e.workflow_cost() for e in self.episodes)

    @property
    def stuck_episodes(self) -> list[Episode]:
        return [e for e in self.episodes if e.attempts > 1]


def summarise_file(path: Path) -> SessionSummary:
    """Reduce one transcript. Subagent logs are the caller's business to skip."""
    summary = SessionSummary(session=path.stem)
    records, _bad = _iter_json_lines(path)

    for rec in records:
        summary.records += 1

        stamp = rec.get("timestamp")
        if isinstance(stamp, str) and summary.started is None:
            try:
                summary.started = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                pass

        for block_input in _tool_uses(rec, SKILL_TOOL_NAME):
            name = _name_from_input(block_input, _SKILL_INPUT_KEYS)
            if name:
                summary.skills_fired.append(name)

        for block_input in _tool_uses(rec, AGENT_TOOL_NAMES):
            name = _name_from_input(block_input, _AGENT_KEYS)
            if name:
                summary.agents_dispatched.append(name)

        attributed = rec.get(ATTRIBUTION_KEY)
        if isinstance(attributed, str) and attributed.strip():
            key = attributed.strip()
            summary.occupancy[key] = summary.occupancy.get(key, 0) + 1

        message = rec.get("message")
        content = (message.get("content") if isinstance(message, dict) else None) or (
            rec.get("content")
        )
        if isinstance(content, list):
            summary.tool_calls += sum(
                1
                for b in content
                if isinstance(b, dict) and b.get("type") == "tool_use"
            )

    summary.episodes = scan_file(path)
    return summary


def scan(root: Path) -> list[SessionSummary]:
    """Every non-subagent transcript under *root*, newest first."""
    if not root.is_dir():
        return []
    out = [
        summarise_file(p)
        for p in sorted(root.rglob("*.jsonl"))
        if "subagents" not in p.parts
    ]
    # Split rather than sort with a sentinel. A single key would need a stand-in
    # for "no date", and transcript timestamps are timezone-aware -- comparing one
    # against a naive `datetime.min` raises. `reverse=True` on a
    # `(started is None, ...)` tuple also puts undated sessions *first*, which is
    # the bug a test caught here. Two lists say what is meant.
    dated = [s for s in out if s.started is not None]
    undated = [s for s in out if s.started is None]
    dated.sort(key=lambda s: s.started, reverse=True)  # type: ignore[arg-type,return-value]
    return dated + undated


def summarise_labels(sample, session_id: str) -> str | None:
    """Compact label summary for one session, or None when it has no records.

    T14: the labeled sample (``src.skill_utility``) attaches human labels to
    real fires. This is a thin read-only projection -- no scoring, no
    aggregation -- so a session report can say which of its fires a human has
    judged used/discarded/misfire.
    """
    counts: dict[str, int] = {}
    for record in sample.records:
        if record.session_id == session_id:
            counts[record.label] = counts.get(record.label, 0) + 1
    if not counts:
        return None
    return ", ".join(f"{label}:{counts[label]}" for label in sorted(counts))


def render(
    sessions: list[SessionSummary],
    *,
    top: int = 8,
    labels: dict[str, str] | None = None,
) -> str:
    if not sessions:
        return (
            "NO_DATA: no transcripts found. That is NOT evidence that no sessions ran -- "
            "check the --transcripts path before concluding anything."
        )

    lines: list[str] = [
        f"{len(sessions)} session(s). Most recent {min(top, len(sessions))}:",
        "",
    ]

    for s in sessions[:top]:
        when = s.started.strftime("%Y-%m-%d %H:%M") if s.started else "unknown date"
        lines.append(f"── {s.session[:12]}  {when}")
        if s.records == 0:
            lines.append(
                "   NO_DATA: 0 records -- not a quiet session; the transcript "
                "was empty or unreadable."
            )
        else:
            lines.append(
                f"   {s.records:>6} records   {s.tool_calls:>4} tool calls   "
                f"{len(s.skills_fired):>2} skill fire(s)   "
                f"{len(s.agents_dispatched):>2} agent dispatch(es)"
            )
        if s.skills_fired:
            lines.append(f"   skills : {', '.join(sorted(set(s.skills_fired)))}")
        if s.agents_dispatched:
            lines.append(f"   agents : {', '.join(sorted(set(s.agents_dispatched)))}")

        if labels:
            labelled = labels.get(s.session)
            if labelled:
                lines.append(f"   labeled: {labelled}")

        heaviest = s.heaviest
        if heaviest and s.turns_loaded:
            name, turns = heaviest
            share = 100 * turns / s.turns_loaded
            lines.append(
                f"   context: {s.turns_loaded} turn(s) loaded; heaviest {name} "
                f"({share:.0f}%)"
            )

        stuck = s.stuck_episodes
        if stuck:
            worst = max(stuck, key=lambda e: e.attempts)
            mins = f"{worst.minutes:.1f} min" if worst.minutes is not None else "? min"
            lines.append(
                f"   friction: {len(stuck)} repeated-failure episode(s), "
                f"{s.refusals} harness refusal(s); worst {worst.attempts} attempts "
                f"over {mins}"
            )
        lines.append("")

    total_refusals = sum(s.refusals for s in sessions)
    total_stuck = sum(len(s.stuck_episodes) for s in sessions)
    lines.append("── across all sessions")
    lines.append(
        f"   {sum(len(s.skills_fired) for s in sessions)} skill fire(s), "
        f"{sum(len(s.agents_dispatched) for s in sessions)} agent dispatch(es), "
        f"{total_stuck} repeated-failure episode(s), "
        f"{total_refusals} individual refusal(s)"
    )
    lines.append(
        "   NB refusals here are counted per *failure*. `retry_episodes` counts "
        "*episodes containing at least one*, so its figure is lower and both are "
        "correct. Two instruments reporting 'refusals' in different units is how a "
        "number becomes folklore -- quote the unit with the number."
    )
    lines.append("")
    lines.append(
        "Read with care. 'context' is turns a skill was LOADED, not turns it "
        "helped -- a skill can hold the window and be ignored. 'refusals' are the "
        "harness stopping work (gate or classifier), which is a workflow cost; an "
        "ordinary failing command is not counted there. No score is produced on "
        "purpose: one figure would hide which number is the bad one."
    )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Per-session view of skills, agents, context and friction."
    )
    p.add_argument("--transcripts", type=Path, required=True)
    p.add_argument("--top", type=int, default=8)
    p.add_argument(
        "--session",
        default=None,
        help="Only sessions whose id starts with this. For inspecting one run.",
    )
    return p


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    if not args.transcripts.is_dir():
        print(f"No such directory: {args.transcripts}", file=sys.stderr)
        sys.exit(1)
    sessions = scan(args.transcripts)
    if args.session:
        sessions = [s for s in sessions if s.session.startswith(args.session)]
    print(render(sessions, top=args.top))


if __name__ == "__main__":
    main()
