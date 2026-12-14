"""Tests for src/lesson_memory.py -- T18 manual lesson promotion.

The chain is Observation → Hypothesis → Lesson. Raw observations are never
mutated. A Core Rule is only created by an explicit operator decision.
Fixtures use the documented B6 ``docs`` misfire (verbatim), the one case in
this corpus with a known label.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.lesson_memory import (
    AUTO_MAX_STAGE,
    FRESHNESS_TIERS,
    STAGES,
    PromotionError,
    Record,
    Store,
    auto_promote,
    chain,
    discard,
    dump_store,
    load_store,
    main,
    promote,
    render,
    render_learned_rules,
    supersede,
    validate_store,
)

DOCS_MISFIRE_QUOTE = (
    "Skill(/docs) — a library-documentation lookup — fired on a request to "
    "*write* a didactic document."
)


def _obs(**overrides) -> dict:
    rec = {
        "id": "obs-docs-b6",
        "stage": "observation",
        "status": "active",
        "parent_id": None,
        "source": "00_System/backlog.md B6",
        "timestamp": "2026-08-04T00:00:00.000Z",
        "task_type": "documentation",
        "actor": "claude-code",
        "capability": "docs",
        "evidence_refs": ["00_System/backlog.md B6"],
        "body": DOCS_MISFIRE_QUOTE,
        "operator_decision": None,
    }
    rec.update(overrides)
    return rec


def _hyp() -> dict:
    return {
        "id": "hyp-occupancy-not-utility",
        "stage": "hypothesis",
        "status": "active",
        "parent_id": "obs-docs-b6",
        "source": "src/skill_attribution.py",
        "timestamp": "2026-08-05T00:00:00.000Z",
        "task_type": "measurement",
        "actor": "claude-code",
        "capability": "skill_attribution",
        "evidence_refs": ["src/skill_attribution.py", "00_System/backlog.md B6"],
        "body": "attributionSkill marks which skill's context a turn ran under, "
        "not whether the model took its advice.",
        "operator_decision": None,
    }


def _lesson() -> dict:
    return {
        "id": "les-human-label",
        "stage": "lesson",
        "status": "active",
        "parent_id": "hyp-occupancy-not-utility",
        "source": "10_Specs/arquitectura/2026-09-13-t14-seleccion-utilidad-skills.md",
        "timestamp": "2026-09-13T00:00:00.000Z",
        "task_type": "measurement",
        "actor": "claude-code",
        "capability": "skill_utility",
        "evidence_refs": [
            "tests/test_skill_utility.py",
            "10_Specs/arquitectura/skill-utility-sample.json",
        ],
        "body": "Discarding is a judgement the harness does not record. "
        "Measuring it needs a human label and a positive control.",
        "operator_decision": None,
    }


def _store(*records: dict) -> dict:
    return {"schema_version": "1", "records": list(records)}


def _write(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "lessons.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class TestLoadAndValidate:
    def test_parses_valid_chain(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _store(_obs(), _hyp(), _lesson()))
        store = load_store(path)
        assert isinstance(store, Store)
        assert len(store.records) == 3
        validate_store(store)

    def test_missing_file_is_empty(self, tmp_path: Path) -> None:
        store = load_store(tmp_path / "nope.json")
        assert store.records == ()

    def test_bad_stage_raises(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _store(_obs(stage="insight")))
        with pytest.raises(ValueError, match="stage"):
            load_store(path)

    def test_orphan_hypothesis_fails_validate(self) -> None:
        from src.lesson_memory import _store_from_dict

        store = _store_from_dict(_store(_hyp()))
        with pytest.raises(ValueError, match="parent"):
            validate_store(store)

    def test_verbatim_b6_quote_survives(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _store(_obs()))
        store = load_store(path)
        assert store.records[0].body == DOCS_MISFIRE_QUOTE


class TestChain:
    def test_walks_observation_to_lesson(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs(), _hyp(), _lesson())))
        walked = chain(store, "les-human-label")
        assert [r.stage for r in walked] == ["observation", "hypothesis", "lesson"]
        assert walked[0].id == "obs-docs-b6"


class TestPromote:
    def test_observation_to_hypothesis_returns_new_store(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs())))
        original_id = store.records[0].id
        original_body = store.records[0].body
        next_store = promote(
            store,
            "obs-docs-b6",
            "hypothesis",
            body="occupancy is not usefulness",
            evidence_refs=("src/skill_attribution.py",),
        )
        assert store.records[0].body == original_body
        assert store.records[0].id == original_id
        assert len(next_store.records) == 2
        assert next_store.records[0].stage == "observation"
        assert next_store.records[1].stage == "hypothesis"
        assert next_store.records[1].parent_id == "obs-docs-b6"

    def test_skipping_a_stage_raises(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs())))
        with pytest.raises(PromotionError, match="hypothesis"):
            promote(store, "obs-docs-b6", "lesson", body="too far")

    def test_core_rule_without_operator_decision_raises(self, tmp_path: Path) -> None:
        recs = [_obs(), _hyp(), _lesson()]
        recs.append(
            {
                **_lesson(),
                "id": "val-1",
                "stage": "validated_lesson",
                "parent_id": "les-human-label",
            }
        )
        recs.append(
            {
                **_lesson(),
                "id": "pat-1",
                "stage": "pattern",
                "parent_id": "val-1",
            }
        )
        recs.append(
            {
                **_lesson(),
                "id": "cand-1",
                "stage": "rule_candidate",
                "parent_id": "pat-1",
            }
        )
        store = load_store(_write(tmp_path, _store(*recs)))
        with pytest.raises(PromotionError, match="operator"):
            promote(store, "cand-1", "core_rule", body="make it a rule")

    def test_core_rule_with_operator_decision_succeeds(self, tmp_path: Path) -> None:
        recs = [_obs(), _hyp(), _lesson()]
        recs.append(
            {
                **_lesson(),
                "id": "val-1",
                "stage": "validated_lesson",
                "parent_id": "les-human-label",
            }
        )
        recs.append(
            {
                **_lesson(),
                "id": "pat-1",
                "stage": "pattern",
                "parent_id": "val-1",
            }
        )
        recs.append(
            {
                **_lesson(),
                "id": "cand-1",
                "stage": "rule_candidate",
                "parent_id": "pat-1",
            }
        )
        store = load_store(_write(tmp_path, _store(*recs)))
        next_store = promote(
            store,
            "cand-1",
            "core_rule",
            body="occupancy is not usefulness",
            operator_decision="operator: recorded in decision-log 2026-09-13",
        )
        assert next_store.records[-1].stage == "core_rule"
        assert next_store.records[-1].operator_decision is not None


class TestStatus:
    def test_discard_preserves_raw(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs())))
        next_store = discard(store, "obs-docs-b6", reason="not reproducible")
        assert store.records[0].status == "active"
        assert next_store.records[0].status == "discarded"
        assert next_store.records[0].body == DOCS_MISFIRE_QUOTE

    def test_supersede_marks_contested_predecessor(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs(), _hyp())))
        next_store = supersede(
            store,
            "hyp-occupancy-not-utility",
            replacement_id="hyp-other",
            reason="B13 contested fact",
        )
        hyp = next(r for r in next_store.records if r.id == "hyp-occupancy-not-utility")
        assert hyp.status == "superseded"


class TestRender:
    def test_render_shows_chain_and_guard(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs(), _hyp(), _lesson())))
        out = render(store)
        assert "observation" in out
        assert "lesson" in out
        assert "operator" in out.lower()
        assert "docs" in out


class TestCli:
    def test_validate_green(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        path = _write(tmp_path, _store(_obs(), _hyp(), _lesson()))
        assert main(["--store", str(path), "--validate"]) == 0
        assert "OK" in capsys.readouterr().out

    def test_validate_red_on_orphan(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        path = _write(tmp_path, _store(_hyp()))
        assert main(["--store", str(path), "--validate"]) == 1
        assert "parent" in capsys.readouterr().err

    def test_no_store_is_clear_error(self, capsys: pytest.CaptureFixture) -> None:
        with pytest.raises(SystemExit) as exc:
            main(["--validate"])
        assert exc.value.code == 2
        assert "--store" in capsys.readouterr().err


def test_stages_match_audit_progression() -> None:
    assert STAGES == (
        "observation",
        "hypothesis",
        "lesson",
        "validated_lesson",
        "pattern",
        "rule_candidate",
        "core_rule",
    )


def test_freshness_and_auto_max_constants() -> None:
    assert FRESHNESS_TIERS == ("pinned", "aging", "perishable")
    assert AUTO_MAX_STAGE == "rule_candidate"


class TestFreshnessAndVerification:
    def test_optional_fields_default_to_none_for_legacy_json(
        self, tmp_path: Path
    ) -> None:
        store = load_store(_write(tmp_path, _store(_obs(), _hyp(), _lesson())))
        for rec in store.records:
            assert rec.freshness_tier is None
            assert rec.last_verified is None
        validate_store(store)

    @pytest.mark.parametrize("tier", ("pinned", "aging", "perishable"))
    def test_valid_freshness_tiers_round_trip(self, tmp_path: Path, tier: str) -> None:
        raw = _obs(freshness_tier=tier, last_verified="2026-11-29T01:00:00Z")
        store = load_store(_write(tmp_path, _store(raw)))
        assert store.records[0].freshness_tier == tier
        assert store.records[0].last_verified == "2026-11-29T01:00:00Z"
        dumped = dump_store(store)
        assert dumped["records"][0]["freshness_tier"] == tier
        assert dumped["records"][0]["last_verified"] == "2026-11-29T01:00:00Z"

    def test_invalid_freshness_tier_raises(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _store(_obs(freshness_tier="immortal")))
        with pytest.raises(ValueError, match="freshness_tier"):
            load_store(path)

    def test_invalid_freshness_tier_caught_by_validate_store(self) -> None:
        bad = Record(
            id="obs-bad",
            stage="observation",
            status="active",
            parent_id=None,
            source="test",
            timestamp="2026-11-29",
            task_type="test",
            actor="agent",
            capability="test",
            evidence_refs=("ref",),
            body="body",
            freshness_tier="bogus",
        )
        with pytest.raises(ValueError, match="freshness_tier"):
            validate_store(Store(schema_version="1", records=(bad,)))

    def test_empty_last_verified_raises(self, tmp_path: Path) -> None:
        path = _write(tmp_path, _store(_obs(last_verified="   ")))
        with pytest.raises(ValueError, match="last_verified"):
            load_store(path)

    def test_discard_and_supersede_preserve_freshness(self, tmp_path: Path) -> None:
        raw = _obs(freshness_tier="aging", last_verified="2026-11-29")
        store = load_store(_write(tmp_path, _store(raw)))
        discarded = discard(store, "obs-docs-b6", reason="stale")
        assert discarded.records[0].freshness_tier == "aging"
        assert discarded.records[0].last_verified == "2026-11-29"
        superseded = supersede(
            store, "obs-docs-b6", replacement_id="obs-new", reason="updated"
        )
        assert superseded.records[0].freshness_tier == "aging"
        assert superseded.records[0].last_verified == "2026-11-29"


class TestAutoPromote:
    def test_advances_step_by_step_up_to_rule_candidate(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs())))
        steps = [
            ("obs-docs-b6", "hyp-1", "hypothesis", "perishable"),
            ("hyp-1", "les-1", "lesson", "aging"),
            ("les-1", "val-1", "validated_lesson", "aging"),
            ("val-1", "pat-1", "pattern", "pinned"),
            ("pat-1", "cand-1", "rule_candidate", "pinned"),
        ]
        for parent_id, new_id, expected_stage, tier in steps:
            store = auto_promote(
                store,
                parent_id,
                new_id=new_id,
                timestamp="2026-11-29T01:30:00Z",
                evidence_refs=("evidence:run-1",),
                freshness_tier=tier,
            )
            latest = store.records[-1]
            assert latest.id == new_id
            assert latest.stage == expected_stage
            assert latest.parent_id == parent_id
            assert latest.freshness_tier == tier
            assert latest.last_verified == "2026-11-29T01:30:00Z"
            assert latest.operator_decision is None
            assert latest.body == DOCS_MISFIRE_QUOTE

        validate_store(store)

        with pytest.raises(PromotionError, match="core_rule"):
            auto_promote(
                store,
                "cand-1",
                new_id="core-1",
                timestamp="2026-11-29T01:35:00Z",
                evidence_refs=("evidence:run-2",),
            )

    def test_empty_evidence_refs_raises(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs())))
        with pytest.raises(PromotionError, match="evidence_refs"):
            auto_promote(
                store,
                "obs-docs-b6",
                new_id="hyp-1",
                timestamp="2026-11-29T01:30:00Z",
                evidence_refs=(),
            )

    def test_custom_body_override(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs())))
        next_store = auto_promote(
            store,
            "obs-docs-b6",
            new_id="hyp-custom",
            timestamp="2026-11-29",
            evidence_refs=("ref:1",),
            body="Refined hypothesis body",
        )
        assert next_store.records[-1].body == "Refined hypothesis body"


class TestRenderLearnedRules:
    def test_filters_active_lesson_and_higher_only(self, tmp_path: Path) -> None:
        discarded_lesson = {
            **_lesson(),
            "id": "les-discarded",
            "status": "discarded",
        }
        active_lesson = {
            **_lesson(),
            "freshness_tier": "pinned",
            "last_verified": "2026-11-29",
        }
        store = load_store(
            _write(
                tmp_path,
                _store(_obs(), _hyp(), active_lesson, discarded_lesson),
            )
        )
        out = render_learned_rules(store)
        assert "title: Learned Rules" in out
        assert "type: context" in out
        assert "tags: [system, learning, rules]" in out
        assert "les-human-label" in out
        assert "pinned" in out
        assert "verified 2026-11-29" in out
        assert "obs-docs-b6" not in out
        assert "hyp-occupancy-not-utility" not in out
        assert "les-discarded" not in out
        assert len(out.encode("utf-8")) <= 4096

    def test_truncates_cleanly_at_record_boundary_within_max_bytes(
        self, tmp_path: Path
    ) -> None:
        recs = [_obs(), _hyp()]
        for i in range(15):
            recs.append(
                {
                    **_lesson(),
                    "id": f"les-item-{i:02d}",
                    "body": f"Lesson body number {i:02d} with enough text to test truncation cleanly.",
                }
            )
        store = load_store(_write(tmp_path, _store(*recs)))
        out = render_learned_rules(store, max_bytes=900)
        assert len(out.encode("utf-8")) <= 900
        assert "Truncated:" in out
        assert "les-item-00" in out
        assert "les-item-14" not in out
        # Every rendered bullet line must be complete (not cut mid-sentence).
        bullet_lines = [line for line in out.splitlines() if line.startswith("- ")]
        assert len(bullet_lines) >= 1
        for line in bullet_lines:
            assert line.endswith("truncation cleanly.")

    def test_empty_eligible_records(self, tmp_path: Path) -> None:
        store = load_store(_write(tmp_path, _store(_obs(), _hyp())))
        out = render_learned_rules(store)
        assert "No active lessons or rules yet" in out
        assert len(out.encode("utf-8")) <= 4096

    def test_cli_render_rules_writes_file_only_when_passed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        store_path = _write(tmp_path, _store(_obs(), _hyp(), _lesson()))
        out_path = tmp_path / "out" / "learned-rules.md"

        assert main(["--store", str(store_path)]) == 0
        assert not out_path.exists()
        capsys.readouterr()

        assert main(["--store", str(store_path), "--render-rules", str(out_path)]) == 0
        assert out_path.is_file()
        written = out_path.read_text(encoding="utf-8")
        assert "les-human-label" in written
        assert len(written.encode("utf-8")) <= 4096
        assert "OK:" in capsys.readouterr().out
