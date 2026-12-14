"""Tests for src/skill_outcome.py -- trigger precision, not trigger success.

The fixture shapes are EXTRACTED from real 2026-08-05 transcripts, not invented.
That distinction is the whole reason this module exists in a session where a
parser tested only against its author's own fixtures was wrong for a day.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.skill_attribution import (
    ATTRIBUTION_KEY,
    OutcomeResult,
    render,
    scan_outcomes,
)


def _fire(*names: str) -> dict:
    """A Skill tool_use record. Shape observed in real transcripts."""
    return {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "tool_use", "name": "Skill", "input": {"skill": n}}
                for n in names
            ]
        },
    }


def _attributed(skill: str) -> dict:
    """An assistant turn produced under an active skill.

    EXTRACTED: the real key set on such records is
    ['agentId', 'attributionAgent', 'attributionPlugin', 'attributionSkill',
     'cwd', 'message', 'sessionId', 'type', 'uuid', ...].
    Trimmed to what the parser touches.
    """
    return {
        "type": "assistant",
        "attributionSkill": skill,
        "attributionPlugin": skill.split(":", 1)[0] if ":" in skill else None,
        "message": {"content": [{"type": "text", "text": "..."}]},
    }


def _write(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


class TestTheKnownCounterExample:
    """The positive control that should have been written first.

    ``docs`` is the one skill in this corpus with a *known* label: it fired on a
    documentation-writing request, was recognised as wrong, and was discarded
    (``backlog.md`` B6). Any instrument claiming to measure "was the fire used"
    must classify ``docs`` as not-used. This one classified it as **used, 39
    turns**, because ``attributionSkill`` marks context occupancy rather than
    usefulness. The module was renamed and its claims narrowed as a result.

    These tests pin the corrected semantics so the wrong claim cannot come back.
    """

    def test_a_loaded_but_ignored_skill_still_shows_turns(self, tmp_path: Path) -> None:
        """The `docs` shape: fired, attributed for many turns, actually ignored.

        The instrument must NOT report this as evidence of usefulness.
        """
        records = [_fire("docs")] + [_attributed("docs") for _ in range(39)]
        _write(tmp_path / "s.jsonl", records)
        r = scan_outcomes(tmp_path)
        assert r.turns == {"docs": 39}
        assert r.attributed() == ["docs"]
        assert r.unattributed_fires() == []

    def test_render_refuses_to_call_occupancy_usefulness(self, tmp_path: Path) -> None:
        out = render(OutcomeResult(fires={"docs": 1}, turns={"docs": 39}))
        assert "NOT usefulness" in out
        assert "cannot tell you whether a skill helped" in out
        assert "Precision" not in out
        assert "DISCARDED" not in out

    def test_a_bootstrap_skill_dominates_by_occupancy_not_merit(self, tmp_path) -> None:
        """3089 turns for using-superpowers is a session span, not 3089 uses."""
        _write(
            tmp_path / "s.jsonl",
            [_attributed("superpowers:using-superpowers") for _ in range(100)]
            + [_fire("council"), _attributed("council")],
        )
        r = scan_outcomes(tmp_path)
        assert r.context_cost()[0] == ("superpowers:using-superpowers", 100)


class TestFiresAndTurns:
    def test_a_fire_with_attributed_turns(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "s.jsonl",
            [_fire("council"), _attributed("council"), _attributed("council")],
        )
        r = scan_outcomes(tmp_path)
        assert r.fires == {"council": 1}
        assert r.turns == {"council": 2}
        assert r.attributed() == ["council"]
        assert r.unattributed_fires() == []

    def test_a_fire_with_no_attributed_turns_is_not_called_discarded(
        self, tmp_path: Path
    ) -> None:
        """Reported, but as 'no turn ran under it' -- a weaker, true claim."""
        _write(tmp_path / "s.jsonl", [_fire("docs"), _attributed("council")])
        r = scan_outcomes(tmp_path)
        assert r.unattributed_fires() == ["docs"]
        assert r.attributed() == []

    def test_turns_without_a_fire_are_reported_separately(self, tmp_path: Path) -> None:
        """Transcripts are a window; the fire may predate it. Not a contradiction."""
        _write(tmp_path / "s.jsonl", [_attributed("superpowers:using-superpowers")])
        r = scan_outcomes(tmp_path)
        assert r.attributed_without_fire() == ["superpowers:using-superpowers"]
        assert r.unattributed_fires() == []

    def test_plugin_namespaced_names_are_kept_intact(self, tmp_path: Path) -> None:
        """`council` and `everything-claude-code:council` are different suppliers."""
        _write(
            tmp_path / "s.jsonl",
            [_attributed("everything-claude-code:council"), _attributed("council")],
        )
        assert scan_outcomes(tmp_path).turns == {
            "everything-claude-code:council": 1,
            "council": 1,
        }


class TestScanning:
    def test_missing_directory_is_empty_not_an_error(self, tmp_path: Path) -> None:
        assert scan_outcomes(tmp_path / "nope").files_scanned == 0

    def test_aggregates_across_nested_files(self, tmp_path: Path) -> None:
        _write(tmp_path / "a" / "s1.jsonl", [_fire("council")])
        _write(tmp_path / "b" / "c" / "s2.jsonl", [_attributed("council")])
        r = scan_outcomes(tmp_path)
        assert r.files_scanned == 2
        assert r.fires == {"council": 1} and r.turns == {"council": 1}

    def test_unparsable_lines_are_counted_not_dropped(self, tmp_path: Path) -> None:
        p = tmp_path / "s.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('{"type":"assistant","attributionSkill":"council"}\nNOT JSON\n')
        r = scan_outcomes(tmp_path)
        assert r.turns == {"council": 1}
        assert r.unparsable_lines == 1

    def test_blank_and_non_string_attribution_is_ignored(self, tmp_path: Path) -> None:
        _write(
            tmp_path / "s.jsonl",
            [
                {"type": "assistant", ATTRIBUTION_KEY: ""},
                {"type": "assistant", ATTRIBUTION_KEY: None},
                {"type": "assistant", ATTRIBUTION_KEY: 42},
            ],
        )
        assert scan_outcomes(tmp_path).turns == {}


class TestZeroIsInterpretable:
    """The lesson from the agent zero, encoded so it cannot be forgotten.

    A report showing 'everything was discarded' and a report showing 'this harness
    does not write attributionSkill' look identical unless the second is named.
    """

    def test_no_attribution_at_all_refuses_to_conclude(self) -> None:
        out = render(OutcomeResult(fires={"docs": 1}, files_scanned=3))
        assert "NOT evidence" in out
        assert ATTRIBUTION_KEY in out
        assert "DISCARDED" not in out

    def test_with_attribution_present_it_reports_occupancy(self) -> None:
        out = render(OutcomeResult(fires={"docs": 1}, turns={"council": 2}))
        assert "TURNS-LOADED" in out
        assert "NOT evidence" not in out


class TestRender:
    def test_a_fire_with_no_turns_is_shown_without_a_verdict(self) -> None:
        out = render(
            OutcomeResult(fires={"docs": 1, "council": 1}, turns={"council": 3})
        )
        assert "no turn ran under it" in out
        assert "Discarded" not in out  # the claim this module may not make

    def test_reports_share_of_context_occupancy(self) -> None:
        out = render(OutcomeResult(fires={"a": 1, "b": 1}, turns={"a": 3, "b": 1}))
        assert "75.0%" in out and "25.0%" in out

    def test_warns_when_lines_were_dropped(self) -> None:
        out = render(OutcomeResult(fires={"a": 1}, turns={"a": 1}, unparsable_lines=2))
        assert "a floor" in out
