"""How long did each skill stay loaded? (**not** whether it was useful.)

``usage_report`` answers "which skills fired, and how often". This answers "and
for how many turns did each one remain attributed" -- which is a **cost** measure,
feeding repo ``SOUL.md`` open question #8, not a quality one.

*(Correction 2026-08-05: an earlier draft of this docstring said 449 records carry
``attributionSkill``. That was ``attributionAgent``'s count, misread from a
diagnostic. The real figure is **4111**. P10 -- a wrong number in a docstring is a
defect, and this one was a copy of the right number for a different field.)*

.. warning::

   **This module was first written to answer ``backlog.md`` B6 -- "was the fire
   used or discarded?" -- and it cannot.** It was corrected on its first contact
   with real data, 2026-08-05, and the correction is the most useful thing in this
   file.

   The first version read ``attributionSkill`` as *"this skill shaped this turn"*.
   Two results from the real transcripts falsified that in one run:

   - ``docs`` -> **39 attributed turns, verdict "used"**. But ``docs`` is *the*
     documented misfire (B6): a library-documentation skill that fired on a
     request to *write* documentation, was recognised as wrong, and was discarded.
     The instrument contradicted the one case with a known label.
   - ``superpowers:using-superpowers`` -> **3089 attributed turns**. Nothing
     shapes work for 3089 turns. That is a session-bootstrap skill staying
     attributed for the whole session.

   So ``attributionSkill`` marks *which skill's context a turn ran under*, not
   whether the model took its advice. **A skill can be loaded, attributed for
   hundreds of turns, and semantically ignored throughout** -- which is precisely
   what the `docs` misfire was, and nothing in the transcript records it.

   **B6 is therefore not answerable from this key**, and the claim that it was
   "free, no hook required" was wrong. Discarding is a judgement the harness does
   not record. Measuring it still needs either an explicit outcome signal or a
   human label.

What the numbers *do* mean, and why they are still worth having:

``fires``
    A ``Skill`` tool_use block. The harness selected the skill.
``attributed turns``
    Turns that ran while the skill was loaded. **Context occupancy.** A skill
    attributed for 3089 turns is a skill whose instructions sat in the window for
    3089 turns, useful or not -- and that is exactly the cost visibility rung 2
    lacks.

Counting is deliberately dumb and deterministic (P5). A zero is reported with the
control that makes it interpretable -- the defect that made the 2026-08-04 agent
measurement worthless, and which this module then reproduced in a new form by
trusting an assumed *meaning* rather than an assumed field name.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

try:
    from src.usage_report import _iter_json_lines, _name_from_input, _tool_uses
except ImportError:  # pragma: no cover - direct-invocation fallback
    from usage_report import (  # type: ignore[no-redef]
        _iter_json_lines,
        _name_from_input,
        _tool_uses,
    )

SKILL_TOOL_NAME = "Skill"

#: Top-level record key naming the skill a turn was produced under. Observed on
#: real transcripts 2026-08-05, not guessed -- see repo ``SOUL.md`` #10.
ATTRIBUTION_KEY = "attributionSkill"

_SKILL_INPUT_KEYS = ("skill", "name", "skill_name", "command")


@dataclass
class OutcomeResult:
    """Fires and attributed turns, per skill, plus what could not be read."""

    fires: dict[str, int] = field(default_factory=dict)
    turns: dict[str, int] = field(default_factory=dict)
    files_scanned: int = 0
    records_scanned: int = 0
    unparsable_lines: int = 0

    def names(self) -> list[str]:
        return sorted(set(self.fires) | set(self.turns))

    def unattributed_fires(self) -> list[str]:
        """Fired, and no turn ran under it.

        **Not the same as "discarded".** The first version of this module called
        these discarded and was wrong -- see the module docstring. A skill can be
        loaded, attributed for hundreds of turns, and ignored the whole time.
        What this actually finds is a fire at the very end of a session, or one
        whose attribution the harness did not write.
        """
        return sorted(n for n, c in self.fires.items() if c and not self.turns.get(n))

    def attributed(self) -> list[str]:
        """Fired, and at least one turn ran while it was loaded."""
        return sorted(n for n in self.fires if self.turns.get(n))

    def attributed_without_fire(self) -> list[str]:
        """Turns attributed to a skill whose fire is outside this window.

        Not an error: transcripts are a window, not a history. Reported so the
        number is not mistaken for a contradiction.
        """
        return sorted(n for n in self.turns if not self.fires.get(n))

    def context_cost(self) -> list[tuple[str, int]]:
        """Skills by turns-loaded, heaviest first. The number that matters here."""
        return sorted(self.turns.items(), key=lambda kv: (-kv[1], kv[0]))


def scan_outcomes(root: Path) -> OutcomeResult:
    """Count fires and attributed turns across every ``.jsonl`` under *root*."""
    result = OutcomeResult()
    if not root.is_dir():
        return result
    for path in sorted(root.rglob("*.jsonl")):
        result.files_scanned += 1
        records, bad = _iter_json_lines(path)
        result.unparsable_lines += bad
        for rec in records:
            result.records_scanned += 1

            for block_input in _tool_uses(rec, SKILL_TOOL_NAME):
                name = _name_from_input(block_input, _SKILL_INPUT_KEYS)
                if name:
                    result.fires[name] = result.fires.get(name, 0) + 1

            attributed = rec.get(ATTRIBUTION_KEY)
            if isinstance(attributed, str) and attributed.strip():
                key = attributed.strip()
                result.turns[key] = result.turns.get(key, 0) + 1
    return result


def render(result: OutcomeResult) -> str:
    """Format the report. A zero is never printed without its control."""
    lines = [
        f"Scanned {result.files_scanned} file(s), {result.records_scanned} record(s)."
    ]

    total_attr = sum(result.turns.values())
    if total_attr == 0:
        # The lesson from the agent zero, encoded rather than remembered.
        lines.append("")
        lines.append(
            f"No '{ATTRIBUTION_KEY}' key found on any record. This is NOT evidence "
            "that skills were discarded -- it is equally consistent with the "
            "harness not writing this key in your version. Check one record by "
            "hand before believing any conclusion below."
        )
        return "\n".join(lines)

    names = result.names()
    if not names:
        lines.append("No skill fires or attributed turns found.")
        return "\n".join(lines)

    width = max(len(n) for n in names)
    total_turns = sum(result.turns.values())
    lines.append("")
    lines.append(f"{'SKILL'.ljust(width)}  FIRES  TURNS-LOADED   SHARE")
    for name, turns in result.context_cost():
        fires = result.fires.get(name, 0)
        share = f"{100 * turns / total_turns:5.1f}%" if total_turns else "    -"
        note = "  (fire outside window)" if turns and not fires else ""
        lines.append(f"{name.ljust(width)}  {fires:>5}  {turns:>12}  {share}{note}")
    for name in result.unattributed_fires():
        lines.append(
            f"{name.ljust(width)}  {result.fires[name]:>5}  {0:>12}      -  "
            "(fired; no turn ran under it)"
        )

    lines.append("")
    lines.append(
        f"Turns loaded, total: {total_turns} across {len(result.turns)} skill(s)."
    )
    lines.append(
        "  TURNS-LOADED is context occupancy, NOT usefulness. A skill can be loaded "
        "for hundreds of turns and ignored throughout -- that is what the `docs` "
        "misfire was. This report cannot tell you whether a skill helped."
    )

    if result.unparsable_lines:
        lines.append("")
        lines.append(
            f"Not counted: {result.unparsable_lines} unparsable line(s). "
            "Counts are a floor."
        )
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Report whether skill fires were used or discarded."
    )
    p.add_argument(
        "--transcripts",
        type=Path,
        required=True,
        help="Claude Code transcript root, e.g. ~/.claude/projects.",
    )
    return p


def main(argv: list[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    if not args.transcripts.is_dir():
        print(f"No such directory: {args.transcripts}", file=sys.stderr)
        sys.exit(1)
    print(render(scan_outcomes(args.transcripts)))


if __name__ == "__main__":
    main()
