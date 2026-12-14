"""Tests for src/usage_report.py -- counting real skill usage from two sources."""

from __future__ import annotations

import json
from pathlib import Path

from src.telemetry import build_event
from src.usage_report import (
    ScanResult,
    _installed_names,
    _iter_json_lines,
    agent_names_in_transcript_record,
    main,
    render,
    scan_transcripts,
    scan_usage_log,
    scan_usage_log_outside_sessions,
    skill_names_in_transcript_record,
)
from tests.fixtures_telemetry import (
    CANONICAL_SKILL_RUN,
    CLAUDE_TRANSCRIPT_RECORD,
    LEGACY_FLAT_FIRE,
)


def _transcript_record(*names: str) -> dict:
    return {
        "type": "assistant",
        "message": {
            "content": [
                {"type": "tool_use", "name": "Skill", "input": {"skill": n}}
                for n in names
            ]
        },
    }


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")


class TestScanUsageLog:
    def test_missing_file_is_empty_not_an_error(self, tmp_path: Path) -> None:
        assert scan_usage_log(tmp_path / "nope.jsonl").counts == {}

    def test_counts_by_skill(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(
            log,
            [{"skill": "council"}, {"skill": "council"}, {"skill": "code-tour"}],
        )
        assert scan_usage_log(log).counts == {"council": 2, "code-tour": 1}

    def test_counts_both_event_kinds(self, tmp_path: Path) -> None:
        """`run` and `fire` records share the file; both are usage."""
        log = tmp_path / "usage.jsonl"
        _write_jsonl(
            log,
            [
                {"skill": "council", "event": "fire"},
                {"skill": "council", "result": "success"},
            ],
        )
        assert scan_usage_log(log).counts == {"council": 2}

    def test_unparsable_lines_are_reported_not_hidden(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        log.write_text('{"skill": "council"}\nNOT JSON\n')
        result = scan_usage_log(log)
        assert result.counts == {"council": 1}
        assert result.unparsable_lines == 1

    def test_records_without_a_skill_are_reported(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [{"skill": None, "event": "fire"}])
        result = scan_usage_log(log)
        assert result.counts == {}
        assert result.unrecognised_shapes == 1

    def test_mixed_real_formats_are_all_counted(self, tmp_path: Path) -> None:
        """M06/TD14: a real usage.jsonl mixes legacy flat and canonical U4."""
        log = tmp_path / "usage.jsonl"
        _write_jsonl(
            log,
            [
                LEGACY_FLAT_FIRE,
                CANONICAL_SKILL_RUN,
                CANONICAL_SKILL_RUN,
            ],
        )
        result = scan_usage_log(log)
        assert result.counts == {"update-config": 1, "using-vault-bridges": 2}
        assert result.unparsable_lines == 0
        assert result.unrecognised_shapes == 0


class TestTranscriptRecords:
    def test_finds_skill_tool_use(self) -> None:
        assert skill_names_in_transcript_record(_transcript_record("council")) == [
            "council"
        ]

    def test_real_transcript_record(self) -> None:
        """M06/TD14: the parser must read a verbatim Claude transcript record."""
        assert skill_names_in_transcript_record(CLAUDE_TRANSCRIPT_RECORD) == ["council"]

    def test_finds_several_in_one_record(self) -> None:
        rec = _transcript_record("council", "code-tour")
        assert skill_names_in_transcript_record(rec) == ["council", "code-tour"]

    def test_ignores_other_tools(self) -> None:
        rec = {
            "message": {
                "content": [{"type": "tool_use", "name": "Bash", "input": {"x": 1}}]
            }
        }
        assert skill_names_in_transcript_record(rec) == []

    def test_accepts_flattened_content(self) -> None:
        rec = {
            "content": [
                {"type": "tool_use", "name": "Skill", "input": {"skill": "council"}}
            ]
        }
        assert skill_names_in_transcript_record(rec) == ["council"]

    def test_accepts_bare_string_input(self) -> None:
        rec = {
            "message": {
                "content": [{"type": "tool_use", "name": "Skill", "input": "council"}]
            }
        }
        assert skill_names_in_transcript_record(rec) == ["council"]

    def test_shapes_it_does_not_understand_degrade_quietly(self) -> None:
        assert skill_names_in_transcript_record({"message": {"content": "text"}}) == []
        assert skill_names_in_transcript_record({}) == []


class TestScanTranscripts:
    def test_missing_directory_is_empty(self, tmp_path: Path) -> None:
        assert scan_transcripts(tmp_path / "nope").counts == {}

    def test_aggregates_across_nested_files(self, tmp_path: Path) -> None:
        _write_jsonl(tmp_path / "a" / "s1.jsonl", [_transcript_record("council")])
        _write_jsonl(
            tmp_path / "b" / "c" / "s2.jsonl",
            [_transcript_record("council"), _transcript_record("code-tour")],
        )
        result = scan_transcripts(tmp_path)
        assert result.counts == {"council": 2, "code-tour": 1}
        assert result.files_scanned == 2


class TestMerge:
    def test_sums_counts_from_both_sources(self) -> None:
        a = ScanResult(counts={"council": 1}, files_scanned=1)
        b = ScanResult(counts={"council": 2, "code-tour": 1}, files_scanned=3)
        merged = a.merge(b)
        assert merged.counts == {"council": 3, "code-tour": 1}
        assert merged.files_scanned == 4

    def test_merge_does_not_mutate_either_side(self) -> None:
        a = ScanResult(counts={"council": 1})
        a.merge(ScanResult(counts={"council": 5}))
        assert a.counts == {"council": 1}

    def test_ranked_is_most_used_first_then_alphabetical(self) -> None:
        r = ScanResult(counts={"b": 1, "a": 1, "c": 9})
        assert r.ranked() == [("c", 9), ("a", 1), ("b", 1)]


class TestRender:
    def test_names_never_invoked_skills(self) -> None:
        r = ScanResult(counts={"council": 2}, files_scanned=1)
        out = render(r, installed={"council", "code-tour", "debugger"})
        assert "Never invoked: 2 of 3 installed" in out
        assert "code-tour" in out and "debugger" in out

    def test_says_so_when_nothing_found(self) -> None:
        assert "No skill invocations found." in render(ScanResult())

    def test_warns_counts_are_a_floor_when_data_was_dropped(self) -> None:
        r = ScanResult(counts={"council": 1}, unparsable_lines=2)
        assert "a floor, not a total" in render(r)

    def test_no_warning_when_nothing_was_dropped(self) -> None:
        assert "a floor" not in render(ScanResult(counts={"council": 1}))


class TestCLI:
    def test_requires_a_source(self, capsys) -> None:
        import pytest

        with pytest.raises(SystemExit) as exc:
            main([])
        assert exc.value.code == 1
        assert "provide --log" in capsys.readouterr().err

    def test_reports_from_both_sources(self, tmp_path: Path, capsys) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [{"skill": "council"}])
        _write_jsonl(tmp_path / "tx" / "s.jsonl", [_transcript_record("council")])
        main(["--log", str(log), "--transcripts", str(tmp_path / "tx")])
        assert "council" in capsys.readouterr().out

    def test_installed_dir_lists_unused(self, tmp_path: Path, capsys) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [{"skill": "council"}])
        skills = tmp_path / "skills"
        (skills / "council").mkdir(parents=True)
        (skills / "unused-one").mkdir(parents=True)
        main(["--log", str(log), "--installed-dir", str(skills)])
        assert "Never invoked: 1 of 2" in capsys.readouterr().out


def _agent_record(*names: str) -> dict:
    return {
        "type": "assistant",
        "message": {
            "content": [
                {
                    "type": "tool_use",
                    "name": "Task",
                    "input": {"subagent_type": n, "prompt": "..."},
                }
                for n in names
            ]
        },
    }


class TestAgentDispatches:
    """Agents go through Task, not Skill -- counting fires said nothing about them."""

    def test_finds_subagent_type(self) -> None:
        assert agent_names_in_transcript_record(_agent_record("planner")) == ["planner"]

    def test_finds_several_in_one_record(self) -> None:
        rec = _agent_record("planner", "python-reviewer")
        assert agent_names_in_transcript_record(rec) == ["planner", "python-reviewer"]

    def test_falls_back_through_plausible_keys(self) -> None:
        rec = {
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Task", "input": {"agent": "coder"}}
                ]
            }
        }
        assert agent_names_in_transcript_record(rec) == ["coder"]

    def test_task_without_an_agent_key_is_not_counted(self) -> None:
        """The default general-purpose agent is not a named agent definition."""
        rec = {
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Task", "input": {"prompt": "do it"}}
                ]
            }
        }
        assert agent_names_in_transcript_record(rec) == []

    def test_skill_blocks_are_not_agents(self) -> None:
        assert agent_names_in_transcript_record(_transcript_record("council")) == []

    def test_agent_blocks_are_not_skills(self) -> None:
        assert skill_names_in_transcript_record(_agent_record("planner")) == []


class TestScanTranscriptsAgentMode:
    def test_counts_agents_when_asked(self, tmp_path: Path) -> None:
        _write_jsonl(
            tmp_path / "s.jsonl",
            [
                _agent_record("planner"),
                _agent_record("planner"),
                _transcript_record("council"),
            ],
        )
        assert scan_transcripts(tmp_path, agents=True).counts == {"planner": 2}

    def test_default_still_counts_skills(self, tmp_path: Path) -> None:
        _write_jsonl(
            tmp_path / "s.jsonl",
            [_agent_record("planner"), _transcript_record("council")],
        )
        assert scan_transcripts(tmp_path).counts == {"council": 1}


class TestInstalledNames:
    def test_agents_are_md_files_skills_are_directories(self, tmp_path: Path) -> None:
        (tmp_path / "planner.md").write_text("x")
        (tmp_path / "coder.md").write_text("x")
        (tmp_path / "a-directory").mkdir()
        assert _installed_names(tmp_path, agents=True) == {"planner", "coder"}
        assert _installed_names(tmp_path, agents=False) == {"a-directory"}


class TestMultipleSuppliers:
    """Installed items come from several suppliers, not one directory.

    ``--installed-dir ~/.claude/skills`` counted 58 and reported "54 of 58 never
    invoked". An enabled ``everything-claude-code`` plugin shipped 183 more, so
    the real figure was ~227 of ~241 and 56 of the 58 were duplicates of plugin
    skills. Same defect as the agent zero: a population narrower than the question.
    """

    def test_names_are_unioned_across_directories(self, tmp_path: Path) -> None:
        loose, plugin = tmp_path / "loose", tmp_path / "plugin"
        (loose / "council").mkdir(parents=True)
        (loose / "only-loose").mkdir()
        (plugin / "council").mkdir(parents=True)  # the duplicate case
        (plugin / "only-plugin").mkdir()
        assert _installed_names([loose, plugin], agents=False) == {
            "council",
            "only-loose",
            "only-plugin",
        }

    def test_a_missing_directory_is_skipped_not_fatal(self, tmp_path: Path) -> None:
        real = tmp_path / "real"
        (real / "a-skill").mkdir(parents=True)
        assert _installed_names([real, tmp_path / "nope"], agents=False) == {"a-skill"}

    def test_cli_accepts_the_flag_more_than_once(self, tmp_path: Path, capsys) -> None:
        _write_jsonl(tmp_path / "tx" / "s.jsonl", [_transcript_record("council")])
        for d, name in ((tmp_path / "d1", "council"), (tmp_path / "d2", "unused")):
            (d / name).mkdir(parents=True)
        main(
            [
                "--transcripts",
                str(tmp_path / "tx"),
                "--installed-dir",
                str(tmp_path / "d1"),
                "--installed-dir",
                str(tmp_path / "d2"),
            ]
        )
        assert "Never invoked: 1 of 2" in capsys.readouterr().out


class TestUnexplainedNamespaceWarning:
    """A denominator that silently excludes a supplier must say so.

    ``everything-claude-code:docker-patterns`` in the counts with no matching
    ``--installed-dir`` means an entire plugin's skills sit outside the "of N
    installed" figure. Silence there is what let 58 stand in for ~241.
    """

    def _run(self, tmp_path: Path, capsys, invoked: str) -> str:
        _write_jsonl(tmp_path / "tx" / "s.jsonl", [_transcript_record(invoked)])
        installed = tmp_path / "skills"
        (installed / "something").mkdir(parents=True)
        main(
            [
                "--transcripts",
                str(tmp_path / "tx"),
                "--installed-dir",
                str(installed),
            ]
        )
        return capsys.readouterr().out

    def test_warns_when_a_namespace_is_unaccounted_for(self, tmp_path, capsys) -> None:
        out = self._run(tmp_path, capsys, "everything-claude-code:docker-patterns")
        assert "WARNING" in out
        assert "everything-claude-code" in out
        assert "in the directories given" in out

    def test_silent_when_every_invocation_is_bare(self, tmp_path, capsys) -> None:
        assert "WARNING" not in self._run(tmp_path, capsys, "council")

    def test_no_warning_when_the_supplier_is_given(
        self, tmp_path: Path, capsys
    ) -> None:
        """Passing a dir holding the namespaced name explains it."""
        _write_jsonl(
            tmp_path / "tx" / "s.jsonl",
            [_transcript_record("everything-claude-code:docker-patterns")],
        )
        d = tmp_path / "plugin"
        (d / "skills" / "docker-patterns").mkdir(parents=True)
        manifest = d / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir()
        manifest.write_text(
            json.dumps({"name": "everything-claude-code"}), encoding="utf-8"
        )
        main(
            [
                "--transcripts",
                str(tmp_path / "tx"),
                "--installed-dir",
                str(d / "skills"),
            ]
        )
        assert "WARNING" not in capsys.readouterr().out


class TestPluginNamespaceInstalledNames:
    """Plugin skills must be counted under their namespaced transcript names.

    ``_installed_names`` used to return bare directory names, so plugin skills
    never matched ``plugin:skill`` counts and every plugin namespace looked
    unexplained -- the denominator defect this report has hit twice.
    """

    def _plugin_tree(self, tmp_path: Path, manifest: str | None) -> None:
        version = tmp_path / "cache" / "plug" / "1.0.0"
        skills = version / "skills"
        (skills / "docker-patterns").mkdir(parents=True)
        (skills / "notes.txt").write_text("not a skill", encoding="utf-8")
        if manifest is not None:
            plug = version / ".claude-plugin"
            plug.mkdir()
            (plug / "plugin.json").write_text(manifest, encoding="utf-8")

    def test_plugin_skills_are_namespaced(self, tmp_path: Path) -> None:
        self._plugin_tree(tmp_path, json.dumps({"name": "everything-claude-code"}))
        skills = tmp_path / "cache" / "plug" / "1.0.0" / "skills"
        assert _installed_names(skills, agents=False) == {
            "everything-claude-code:docker-patterns"
        }

    def test_loose_skills_stay_bare(self, tmp_path: Path) -> None:
        loose = tmp_path / "skills"
        (loose / "council").mkdir(parents=True)
        assert _installed_names(loose, agents=False) == {"council"}

    def test_malformed_manifest_degrades_to_bare(self, tmp_path: Path) -> None:
        self._plugin_tree(tmp_path, "{not json")
        skills = tmp_path / "cache" / "plug" / "1.0.0" / "skills"
        assert _installed_names(skills, agents=False) == {"docker-patterns"}

    def test_manifest_without_name_degrades_to_bare(self, tmp_path: Path) -> None:
        self._plugin_tree(tmp_path, json.dumps({"version": "1.0.0"}))
        skills = tmp_path / "cache" / "plug" / "1.0.0" / "skills"
        assert _installed_names(skills, agents=False) == {"docker-patterns"}


class TestIterJsonLinesPrefilter:
    """``require`` skips lines that cannot hold a counted record.

    A Skill fire necessarily carries the literal ``"Skill"`` inside a
    ``tool_use`` block, so everything else can skip parsing -- but junk that
    DOES carry the marker must still be reported as unparsable, not dropped.
    """

    def test_skips_lines_without_required_marker(self, tmp_path: Path) -> None:
        f = tmp_path / "t.jsonl"
        f.write_text(
            '{"a": 1}\n'
            '{"type": "tool_use", "name": "Skill", "input": {"skill": "council"}}\n',
            encoding="utf-8",
        )
        records, bad = _iter_json_lines(f, require=('"tool_use"', '"Skill"'))
        assert len(records) == 1
        assert bad == 0

    def test_marked_junk_still_counts_as_unparsable(self, tmp_path: Path) -> None:
        f = tmp_path / "t.jsonl"
        f.write_text('"Skill" broken {json\n', encoding="utf-8")
        records, bad = _iter_json_lines(f, require=('"Skill"',))
        assert records == []
        assert bad == 1

    def test_undecodable_candidate_counts_as_unparsable(self, tmp_path: Path) -> None:
        """Bytes-level filtering must not lose the honest bad-line count."""
        f = tmp_path / "t.jsonl"
        f.write_bytes(b'"Skill" \xff\xfe broken\n')
        records, bad = _iter_json_lines(f, require=('"Skill"',))
        assert records == []
        assert bad == 1

    def test_no_require_parses_everything(self, tmp_path: Path) -> None:
        f = tmp_path / "t.jsonl"
        f.write_text('{"skill": "council"}\n', encoding="utf-8")
        records, bad = _iter_json_lines(f)
        assert len(records) == 1
        assert bad == 0


class TestParallelStrategy:
    """Forced pool and in-process scans must agree; auto mode picks by size."""

    @staticmethod
    def _corpus(tmp_path: Path, n: int) -> Path:
        root = tmp_path / "tx"
        for i in range(n):
            _write_jsonl(
                root / f"s{i}.jsonl",
                [_transcript_record(f"council"), {"type": "user", "message": "hi"}],
            )
        return root

    def test_forced_modes_produce_identical_counts(self, tmp_path: Path) -> None:
        root = self._corpus(tmp_path, 3)
        pooled = scan_transcripts(root, parallel=True)
        inline = scan_transcripts(root, parallel=False)
        assert pooled.counts == inline.counts == {"council": 3}
        assert pooled.files_scanned == inline.files_scanned == 3

    def test_auto_stays_in_process_below_threshold(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from src import usage_report as mod

        def _boom(*a, **k):
            raise AssertionError("pool spawned below threshold")

        monkeypatch.setattr(mod, "ProcessPoolExecutor", _boom)
        result = scan_transcripts(self._corpus(tmp_path, 2))  # auto: 2 < 8
        assert result.counts == {"council": 2}

    def test_auto_spawns_pool_at_or_above_threshold(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from src import usage_report as mod

        calls = []

        class _SpyExecutor(mod.ProcessPoolExecutor):
            def __init__(self, *a, **k):
                calls.append(1)
                super().__init__(*a, **k)

        monkeypatch.setattr(mod, "ProcessPoolExecutor", _SpyExecutor)
        result = scan_transcripts(self._corpus(tmp_path, mod.POOL_MIN_FILES))
        assert calls == [1]
        assert result.counts == {"council": mod.POOL_MIN_FILES}


class TestLogTranscriptDedup:
    """Merging log + transcripts must count shared sessions once, not twice."""

    @staticmethod
    def _tx_root(tmp_path: Path, session: str) -> Path:
        root = tmp_path / "tx"
        _write_jsonl(root / f"{session}.jsonl", [_transcript_record("council")])
        return root

    def test_covered_fire_is_dropped(self, tmp_path: Path) -> None:
        root = self._tx_root(tmp_path, "s1")
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [{"skill": "council", "session_id": "s1"}])
        tx = scan_transcripts(root)
        uncovered, dropped = scan_usage_log_outside_sessions(log, tx.session_ids)
        assert tx.session_ids == {"s1"}
        assert dropped == 1
        assert tx.merge(uncovered).counts == {"council": 1}

    def test_uncovered_session_stays_additive(self, tmp_path: Path) -> None:
        root = self._tx_root(tmp_path, "s1")
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [{"skill": "council", "session_id": "other"}])
        uncovered, dropped = scan_usage_log_outside_sessions(
            log, scan_transcripts(root).session_ids
        )
        assert dropped == 0
        assert uncovered.counts == {"council": 1}

    def test_legacy_entry_without_session_id_is_kept(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [{"skill": "guide-shortform"}])
        uncovered, dropped = scan_usage_log_outside_sessions(log, {"s1"})
        assert dropped == 0
        assert uncovered.counts == {"guide-shortform": 1}

    def test_merge_unions_session_ids(self) -> None:
        assert ScanResult(session_ids={"a"}).merge(
            ScanResult(session_ids={"b"})
        ).session_ids == {"a", "b"}


def _u4_fire(skill: str | None = "council", session: str | None = "s9") -> dict:
    """One envelope-shaped fire as ``skill_usage_hook`` writes it since U4."""
    return build_event(
        "skill_fire",
        payload={"skill": skill, "cwd": "/repo"},
        result_status="unknown",
        session_id=session,
        runtime="claude-code",
        timestamp="2026-08-24T12:00:00.000Z",
    )


class TestUsageLogMixedShapes:
    """usage.jsonl carries legacy flat lines and U4 envelopes side by side."""

    def test_envelope_fire_is_counted(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [_u4_fire()])
        result = scan_usage_log(log)
        assert result.counts == {"council": 1}
        assert result.unrecognised_shapes == 0

    def test_mixed_file_counts_both_shapes_honestly(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(
            log,
            [
                {"timestamp": "t", "event": "fire", "skill": "council"},  # legacy
                _u4_fire(skill="guide-shortform"),  # U4
                {"no_skill_here": True},  # junk: neither shape carries a name
            ],
        )
        result = scan_usage_log(log)
        assert result.counts == {"council": 1, "guide-shortform": 1}
        assert result.unrecognised_shapes == 1

    def test_envelope_without_payload_name_is_not_guessed(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [_u4_fire(skill=None)])
        result = scan_usage_log(log)
        assert result.counts == {}
        assert result.unrecognised_shapes == 1

    def test_dedup_drops_covered_u4_session(self, tmp_path: Path) -> None:
        root = tmp_path / "tx"
        _write_jsonl(root / "s9.jsonl", [_transcript_record("council")])
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [_u4_fire(session="s9")])
        tx = scan_transcripts(root)
        uncovered, dropped = scan_usage_log_outside_sessions(log, tx.session_ids)
        assert dropped == 1
        assert tx.merge(uncovered).counts == {"council": 1}

    def test_dedup_keeps_uncovered_u4_session(self, tmp_path: Path) -> None:
        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [_u4_fire(session="elsewhere")])
        uncovered, dropped = scan_usage_log_outside_sessions(log, {"s1"})
        assert dropped == 0
        assert uncovered.counts == {"council": 1}

    def test_skill_run_envelope_is_counted_too(self, tmp_path: Path) -> None:
        """skill_logger writes skill_run events; same reader, no branching."""
        log = tmp_path / "usage.jsonl"
        _write_jsonl(
            log,
            [
                build_event(
                    "skill_run",
                    payload={"skill": "python-testing"},
                    result_status="success",
                    session_id="s7",
                    runtime="claude-code",
                ),
                _u4_fire(skill="python-testing", session="s8"),
            ],
        )
        result = scan_usage_log(log)
        assert result.counts == {"python-testing": 2}
        assert result.unrecognised_shapes == 0
        uncovered, dropped = scan_usage_log_outside_sessions(log, {"s7"})
        assert dropped == 1  # the covered run; the fire stays additive


class TestAgentCLI:
    def test_agents_with_log_is_rejected(self, tmp_path: Path, capsys) -> None:
        """usage.jsonl holds skill events only; silently merging would mislead."""
        import pytest

        log = tmp_path / "usage.jsonl"
        _write_jsonl(log, [{"skill": "council"}])
        with pytest.raises(SystemExit) as exc:
            main(["--log", str(log), "--agents"])
        assert exc.value.code == 1
        assert "skill events only" in capsys.readouterr().err

    def test_reports_never_invoked_agents(self, tmp_path: Path, capsys) -> None:
        _write_jsonl(tmp_path / "tx" / "s.jsonl", [_agent_record("planner")])
        agents = tmp_path / "agents"
        agents.mkdir()
        (agents / "planner.md").write_text("x")
        (agents / "unused.md").write_text("x")
        main(
            [
                "--transcripts",
                str(tmp_path / "tx"),
                "--installed-dir",
                str(agents),
                "--agents",
            ]
        )
        out = capsys.readouterr().out
        assert "Never invoked: 1 of 2" in out
        assert "unused" in out


class TestZeroIsInterpretable:
    """A zero must distinguish 'never named an agent' from 'parser matched nothing'."""

    def test_unnamed_task_calls_are_counted_separately(self, tmp_path: Path) -> None:
        rec = {
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Task", "input": {"prompt": "go"}}
                ]
            }
        }
        _write_jsonl(tmp_path / "s.jsonl", [rec, rec, _agent_record("planner")])
        r = scan_transcripts(tmp_path, agents=True)
        assert r.counts == {"planner": 1}
        assert r.unnamed_dispatches == 2

    def test_skill_mode_does_not_count_dispatches(self, tmp_path: Path) -> None:
        rec = {
            "message": {
                "content": [
                    {"type": "tool_use", "name": "Task", "input": {"prompt": "go"}}
                ]
            }
        }
        _write_jsonl(tmp_path / "s.jsonl", [rec])
        assert scan_transcripts(tmp_path).unnamed_dispatches == 0

    def test_zero_with_dispatches_says_agents_were_never_named(self) -> None:
        out = render(ScanResult(unnamed_dispatches=7), agents=True)
        assert "no named agent: 7" in out
        assert (
            "never selected" in out
            or "never selected." in out
            or "was ever selected" in out
        )

    def test_zero_without_dispatches_names_the_tools_it_searched_for(self) -> None:
        """A zero must expose the assumption that could invalidate it.

        The 2026-08-04 wording asserted "Task was never used at all" while
        searching for a tool this harness does not have. Naming the searched
        tools in the output is what makes the claim checkable by a reader.
        """
        out = render(ScanResult(unnamed_dispatches=0), agents=True)
        assert "Agent" in out
        assert "another name in this harness" in out

    def test_render_says_agent_not_skill_in_agent_mode(self) -> None:
        assert "No agent invocations found." in render(ScanResult(), agents=True)
        assert "No skill invocations found." in render(ScanResult())

    def test_merge_carries_unnamed_dispatches(self) -> None:
        merged = ScanResult(unnamed_dispatches=2).merge(
            ScanResult(unnamed_dispatches=3)
        )
        assert merged.unnamed_dispatches == 5


#: EXTRACTED from a real transcript, not invented: the record shape observed in
#: ``~/.claude/projects/**/subagents/`` on 2026-08-05. Every field below was
#: printed by the diagnostic; nothing here is a guess. Trimmed to the keys the
#: parser touches, with identifiers replaced.
#:
#: This fixture exists because every other agent test in this file builds its
#: own record with ``"name": "Task"`` -- the shape the parser assumed. Twenty-three
#: tests passed against a parser that could not see a single real dispatch,
#: because the tests and the code shared one wrong premise. A fixture copied from
#: the data is the only kind that can disagree with the code.
_REAL_DISPATCH_RECORD = {
    "type": "assistant",
    "isSidechain": False,
    "sessionId": "00000000-0000-0000-0000-000000000000",
    "uuid": "11111111-1111-1111-1111-111111111111",
    "message": {
        "role": "assistant",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_000000000000000000000000",
                "name": "Agent",
                "input": {
                    "subagent_type": "security-reviewer",
                    "description": "Review changes",
                    "prompt": "...",
                },
            }
        ],
    },
}


class TestRealTranscriptShape:
    """The regression that 23 green tests missed.

    The dispatch tool is named ``Agent`` in this harness. ``usage_report`` looked
    for ``Task``, found nothing, and reported a confident zero that was copied
    into four documents as a finding.
    """

    def test_agent_tool_dispatch_is_counted(self) -> None:
        assert agent_names_in_transcript_record(_REAL_DISPATCH_RECORD) == [
            "security-reviewer"
        ]

    def test_agent_dispatch_is_not_counted_as_a_skill(self) -> None:
        assert skill_names_in_transcript_record(_REAL_DISPATCH_RECORD) == []

    def test_agent_dispatch_is_not_miscounted_as_unnamed(self, tmp_path: Path) -> None:
        """It carries subagent_type, so it must not land in the default bucket."""
        _write_jsonl(tmp_path / "s.jsonl", [_REAL_DISPATCH_RECORD])
        result = scan_transcripts(tmp_path, agents=True)
        assert result.counts == {"security-reviewer": 1}
        assert result.unnamed_dispatches == 0

    def test_legacy_task_name_still_counted(self, tmp_path: Path) -> None:
        """Older harness versions named it Task; dropping that would be a new blind spot."""
        _write_jsonl(tmp_path / "s.jsonl", [_agent_record("planner")])
        assert scan_transcripts(tmp_path, agents=True).counts == {"planner": 1}

    def test_todo_tools_are_not_dispatches(self, tmp_path: Path) -> None:
        """TaskCreate/TaskUpdate/TaskList are the todo list, not the agent tool.

        They outnumber real dispatches ~28:1 in the observed transcripts, so a
        prefix match instead of equality would have swamped the count.
        """
        rec = {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "name": name,
                        "input": {"subject": "x", "description": "y"},
                    }
                    for name in ("TaskCreate", "TaskUpdate", "TaskList", "TaskOutput")
                ]
            },
        }
        _write_jsonl(tmp_path / "s.jsonl", [rec])
        result = scan_transcripts(tmp_path, agents=True)
        assert result.counts == {}
        assert result.unnamed_dispatches == 0

    def test_non_dict_message_does_not_crash(self, tmp_path: Path) -> None:
        """Real transcripts carry records whose `message` is not a mapping."""
        _write_jsonl(tmp_path / "s.jsonl", [{"type": "summary", "message": "text"}])
        assert scan_transcripts(tmp_path, agents=True).counts == {}
