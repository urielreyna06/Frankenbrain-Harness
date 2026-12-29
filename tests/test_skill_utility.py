"""Tests for src/skill_utility.py -- the labeled-sample selection instrument.

T14: measure selection and utility of skills/agents. The labeled sample is a
human-labelled set of real fires; the ``docs`` misfire is the positive control
that validates the labelling method. Fixtures are verbatim from real sources
(see ``fixtures_skill_utility.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.skill_utility import (
    LABELS,
    PositiveControlError,
    ProviderResolution,
    Sample,
    SampleRecord,
    calibration_summary,
    count_labels,
    load_sample,
    mentor_drift_dispatches,
    render,
    resolve_provider,
    validate_sample,
)
from tests.fixtures_skill_utility import (
    DOC_DRIFT_AGENT_RECORD,
    DOC_DRIFT_USER_QUOTE,
    DOCS_MISFIRE_QUOTE,
    DOCS_SESSION,
    SAMPLE_CONTROL_MISLABELED,
    SAMPLE_WITHOUT_CONTROL,
    VALID_SAMPLE,
)


def _write_sample(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class TestLoadSample:
    def test_parses_valid_file(self, tmp_path: Path) -> None:
        path = _write_sample(tmp_path, VALID_SAMPLE)
        sample = load_sample(path)
        assert isinstance(sample, Sample)
        assert sample.schema_version == "1"
        assert len(sample.records) == 6

    def test_missing_file_returns_empty_not_error(self, tmp_path: Path) -> None:
        sample = load_sample(tmp_path / "nope.json")
        assert sample.records == ()

    def test_missing_schema_version_raises(self, tmp_path: Path) -> None:
        data = dict(VALID_SAMPLE)
        del data["schema_version"]
        path = _write_sample(tmp_path, data)
        with pytest.raises(ValueError, match="schema_version"):
            load_sample(path)

    def test_bad_label_raises(self, tmp_path: Path) -> None:
        data = dict(VALID_SAMPLE)
        data["records"] = [{**data["records"][0], "label": "maybe"}]
        path = _write_sample(tmp_path, data)
        with pytest.raises(ValueError, match="label"):
            load_sample(path)

    def test_bad_provider_kind_raises(self, tmp_path: Path) -> None:
        data = dict(VALID_SAMPLE)
        data["records"] = [{**data["records"][0], "provider": {"kind": "mystery"}}]
        path = _write_sample(tmp_path, data)
        with pytest.raises(ValueError, match="provider"):
            load_sample(path)


class TestPositiveControl:
    def test_valid_sample_passes(self) -> None:
        sample = (
            load_sample.__wrapped__ if hasattr(load_sample, "__wrapped__") else None
        )
        # Build a Sample directly from the fixture dict via the loader on a temp
        # file is covered above; here validate the parsed object.
        from src.skill_utility import _sample_from_dict

        sample = _sample_from_dict(VALID_SAMPLE)
        validate_sample(sample)  # must not raise

    def test_sample_without_control_fails(self) -> None:
        from src.skill_utility import _sample_from_dict

        sample = _sample_from_dict(SAMPLE_WITHOUT_CONTROL)
        with pytest.raises(PositiveControlError, match=DOCS_SESSION):
            validate_sample(sample)

    def test_control_mislabeled_fails(self) -> None:
        from src.skill_utility import _sample_from_dict

        sample = _sample_from_dict(SAMPLE_CONTROL_MISLABELED)
        with pytest.raises(PositiveControlError, match="misfire"):
            validate_sample(sample)

    def test_control_quote_is_verbatim_b6(self) -> None:
        """The positive control's evidence must be the documented B6 sentence."""
        from src.skill_utility import _sample_from_dict

        sample = _sample_from_dict(VALID_SAMPLE)
        docs = next(r for r in sample.records if r.skill == "docs")
        assert docs.evidence_quote == DOCS_MISFIRE_QUOTE


class TestCountLabels:
    def test_counts_each_label(self) -> None:
        from src.skill_utility import _sample_from_dict

        sample = _sample_from_dict(VALID_SAMPLE)
        counts = count_labels(sample)
        assert counts["used"] == 4
        assert counts["discarded"] == 1
        assert counts["misfire"] == 1

    def test_labels_are_the_contract(self) -> None:
        assert LABELS == ("used", "discarded", "misfire")


def _catalog(vault: Path):
    from src.capability_catalog import build_catalog

    return build_catalog(vault)


def _installed(skills: Path, agents: Path, plugins: list[Path] | None = None) -> dict:
    return {"skills": [skills], "agents": [agents], "plugins": plugins or []}


class TestResolveProvider:
    def test_namespaced_plugin_resolves(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        plugin = tmp_path / "superpowers" / "6.3.0"
        (plugin / "skills" / "test-driven-development").mkdir(parents=True)
        (plugin / ".claude-plugin").mkdir()
        (plugin / ".claude-plugin" / "plugin.json").write_text(
            '{"name": "superpowers"}', encoding="utf-8"
        )
        installed = _installed(skills, agents, [plugin])
        res = resolve_provider(
            "superpowers:test-driven-development",
            "2026-08-15T22:24:15.531Z",
            _catalog(tmp_path / "vault"),
            None,
            installed,
            plugin_versions={"superpowers": "6.3.0"},
        )
        assert res.provider == "plugin"
        assert res.name == "superpowers"
        assert res.version == "6.3.0"

    def test_bare_name_in_plugin_resolves(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        plugin = tmp_path / "superpowers" / "6.3.0"
        (plugin / "skills" / "test-driven-development").mkdir(parents=True)
        (plugin / ".claude-plugin").mkdir()
        (plugin / ".claude-plugin" / "plugin.json").write_text(
            '{"name": "superpowers"}', encoding="utf-8"
        )
        installed = _installed(skills, agents, [plugin])
        res = resolve_provider(
            "test-driven-development",
            "2026-08-13T17:26:18.996Z",
            _catalog(tmp_path / "vault"),
            None,
            installed,
            plugin_versions={"superpowers": "6.3.0"},
        )
        assert res.provider == "plugin"
        assert res.name == "superpowers"

    @pytest.mark.usefixtures("require_symlinks")
    def test_vault_symlink_resolves_to_vault(self, tmp_path: Path) -> None:
        vault = tmp_path / "vault"
        skills_dir = vault / "30_Skills" / "skills"
        skills_dir.mkdir(parents=True)
        (skills_dir / "using-vault-bridges").mkdir()
        (skills_dir / "using-vault-bridges" / "SKILL.md").write_text(
            "---\nname: using-vault-bridges\ndescription: vault bridges\n---\n",
            encoding="utf-8",
        )
        skills = tmp_path / "skills"
        skills.mkdir()
        (skills / "using-vault-bridges").symlink_to(
            skills_dir / "using-vault-bridges", target_is_directory=True
        )
        agents = tmp_path / "agents"
        agents.mkdir()
        installed = _installed(skills, agents)
        res = resolve_provider(
            "using-vault-bridges",
            "2026-08-10T14:19:16.046Z",
            _catalog(vault),
            None,
            installed,
        )
        assert res.provider == "vault"
        assert res.name == "using-vault-bridges"

    def test_loose_real_dir_resolves_to_loose(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        (skills / "learned").mkdir()
        installed = _installed(skills, agents)
        res = resolve_provider(
            "learned",
            "2026-08-10T00:00:00.000Z",
            _catalog(tmp_path / "vault"),
            None,
            installed,
        )
        assert res.provider == "loose"
        assert res.name == "learned"

    def test_unknown_name_resolves_to_unknown(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        installed = _installed(skills, agents)
        for name in ("update-config", "resume", "docs"):
            res = resolve_provider(
                name,
                "2026-08-05T16:45:27.774Z",
                _catalog(tmp_path / "vault"),
                None,
                installed,
            )
            assert res.provider == "unknown", name


class TestVersionAtFire:
    def test_pre_update_fire_flags_liability(self, tmp_path: Path) -> None:
        """superpowers was updated 2026-08-23 from 5.1.0 to 6.3.0 (manifest)."""
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        plugin = tmp_path / "superpowers" / "6.3.0"
        (plugin / "skills" / "systematic-debugging").mkdir(parents=True)
        (plugin / ".claude-plugin").mkdir()
        (plugin / ".claude-plugin" / "plugin.json").write_text(
            '{"name": "superpowers"}', encoding="utf-8"
        )
        installed = _installed(skills, agents, [plugin])
        manifest = [
            {
                "id": "superpowers",
                "kind": "plugin",
                "source": {"repo": "x", "pin": "6.3.0", "license": "MIT"},
                "harvest": {
                    "local_path": "home/example/.claude/plugins/cache/superpowers",
                    "base_path": None,
                    "base_commit": None,
                    "adopted": None,
                    "status": "actualizado 2026-08-23 desde 5.1.0",
                },
                "provenance_gap": False,
            }
        ]
        res = resolve_provider(
            "systematic-debugging",
            "2026-08-10T00:00:00.000Z",
            _catalog(tmp_path / "vault"),
            manifest,
            installed,
            plugin_versions={"superpowers": "6.3.0"},
        )
        assert res.version_at_fire == "5.1.0"
        assert "2026-08-23" in res.note

    def test_post_update_fire_has_no_liability(self, tmp_path: Path) -> None:
        skills = tmp_path / "skills"
        agents = tmp_path / "agents"
        skills.mkdir()
        agents.mkdir()
        plugin = tmp_path / "superpowers" / "6.3.0"
        (plugin / "skills" / "systematic-debugging").mkdir(parents=True)
        (plugin / ".claude-plugin").mkdir()
        (plugin / ".claude-plugin" / "plugin.json").write_text(
            '{"name": "superpowers"}', encoding="utf-8"
        )
        installed = _installed(skills, agents, [plugin])
        manifest = [
            {
                "id": "superpowers",
                "kind": "plugin",
                "source": {"repo": "x", "pin": "6.3.0", "license": "MIT"},
                "harvest": {
                    "local_path": "home/example/.claude/plugins/cache/superpowers",
                    "base_path": None,
                    "base_commit": None,
                    "adopted": None,
                    "status": "actualizado 2026-08-23 desde 5.1.0",
                },
                "provenance_gap": False,
            }
        ]
        res = resolve_provider(
            "systematic-debugging",
            "2026-08-29T02:39:14.850Z",
            _catalog(tmp_path / "vault"),
            manifest,
            installed,
            plugin_versions={"superpowers": "6.3.0"},
        )
        assert res.version_at_fire is None


class TestMentorDriftDispatches:
    def test_finds_doc_drift_and_not_mentor(self, tmp_path: Path) -> None:
        tx = tmp_path / "tx"
        tx.mkdir()
        (tx / "b257c11a-3428-4fce-b45a-3a718e7ce062.jsonl").write_text(
            json.dumps(
                {
                    "type": "user",
                    "message": {"role": "user", "content": DOC_DRIFT_USER_QUOTE},
                }
            )
            + "\n"
            + json.dumps(DOC_DRIFT_AGENT_RECORD)
            + "\n",
            encoding="utf-8",
        )
        found = mentor_drift_dispatches(tx)
        assert len(found) == 1
        session, agent, quote = found[0]
        assert agent == "doc-drift"
        assert DOC_DRIFT_USER_QUOTE in quote

    def test_empty_dir_returns_empty(self, tmp_path: Path) -> None:
        assert mentor_drift_dispatches(tmp_path / "nope") == []


class TestRender:
    def test_render_shows_labels_and_control(self) -> None:
        from src.skill_utility import _sample_from_dict

        sample = _sample_from_dict(VALID_SAMPLE)
        out = render(sample)
        assert "used" in out
        assert "discarded" in out
        assert "misfire" in out
        assert "docs" in out
        assert "occupancy" in out.lower() or "usefulness" in out.lower()

    def test_render_states_mentor_drift_observation(self) -> None:
        from src.skill_utility import _sample_from_dict

        sample = _sample_from_dict(VALID_SAMPLE)
        out = render(
            sample,
            mentor_drift=[("b257c11a", "doc-drift", DOC_DRIFT_USER_QUOTE)],
        )
        assert "doc-drift" in out
        assert "mentor" in out


class TestCli:
    def test_no_sample_is_clear_error(self, capsys: pytest.CaptureFixture) -> None:
        from src.skill_utility import main

        with pytest.raises(SystemExit) as exc:
            main(["--validate"])
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "--sample" in err

    def test_validate_green_on_valid_sample(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        from src.skill_utility import main

        path = _write_sample(tmp_path, VALID_SAMPLE)
        code = main(["--sample", str(path), "--validate"])
        assert code == 0
        assert "OK" in capsys.readouterr().out

    def test_validate_red_on_missing_control(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        from src.skill_utility import main

        path = _write_sample(tmp_path, SAMPLE_WITHOUT_CONTROL)
        code = main(["--sample", str(path), "--validate"])
        assert code == 1
        assert DOCS_SESSION in capsys.readouterr().err


def _rec(skill: str, session: str, label: str, routed: bool = True) -> SampleRecord:
    return SampleRecord(
        session_id=session,
        timestamp="",
        skill=skill,
        label=label,
        labeler="t",
        evidence_quote="",
        evidence_source="",
        provider={"kind": "vault"},
        routed=routed,
    )


def _calibration_sample(*extra: SampleRecord) -> Sample:
    control = _rec("docs", DOCS_SESSION, "misfire", routed=False)  # agreement
    return Sample("1", LABELS, {}, (control, *extra))


class TestCalibrationSummary:
    def test_three_agreements_one_false_pass_one_false_fail(self) -> None:
        sample = _calibration_sample(
            _rec("a", "1", "used"),
            _rec("a", "2", "discarded", routed=False),
            _rec("a", "3", "discarded"),  # false_pass
            _rec("a", "4", "used", routed=False),  # false_fail
        )
        summary = calibration_summary(sample)
        assert summary["a"] == {"agreement": 2, "false_pass": 1, "false_fail": 1}
        assert summary["docs"] == {"agreement": 1, "false_pass": 0, "false_fail": 0}

    def test_per_skill_separation(self) -> None:
        sample = _calibration_sample(
            _rec("a", "1", "misfire"),
            _rec("b", "2", "used", routed=False),
        )
        summary = calibration_summary(sample)
        assert summary["a"]["false_pass"] == 1
        assert summary["b"]["false_fail"] == 1

    def test_positive_control_still_required(self) -> None:
        with pytest.raises(PositiveControlError):
            calibration_summary(Sample("1", LABELS, {}, (_rec("a", "1", "used"),)))

    def test_routed_defaults_true(self) -> None:
        record = SampleRecord("s", "", "a", "used", "t", "", "", {"kind": "vault"})
        assert record.routed is True
