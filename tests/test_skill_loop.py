import json
from pathlib import Path

import pytest

from src.run_skill import (
    LogWriteError,
    SkillNotFoundError,
    SkillResult,
    run_skill,
)
from src.telemetry import content_sha256


def _write_index(vault_root: Path, *skills: str) -> None:
    index_dir = vault_root / "30_Skills"
    index_dir.mkdir(parents=True, exist_ok=True)
    lines = ["# Skills Index\n", "## Skill Bridges\n"]
    lines += [f"- Desc — [[{s}]]\n" for s in skills]
    (index_dir / "skills-index.md").write_text("".join(lines), encoding="utf-8")


def _write_impl(vault_root: Path, skill: str, body: str) -> None:
    """Write 30_Skills/<skill>.md so _resolve_criteria has something to read."""
    (vault_root / "30_Skills").mkdir(parents=True, exist_ok=True)
    (vault_root / "30_Skills" / f"{skill}.md").write_text(body, encoding="utf-8")


def _read_log(vault_root: Path) -> list[dict]:
    log = vault_root / "30_Skills" / "usage.jsonl"
    return [
        json.loads(ln)
        for ln in log.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]


class TestRunSkill:
    def test_returns_skill_result_and_writes_log(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-python-testing")
        result = run_skill(
            skill_id="impl-python-testing",
            input_text="verify the login flow works",
            output_text="done and verified",
            vault_root=tmp_path,
        )
        assert isinstance(result, SkillResult)
        assert result.skill_id == "impl-python-testing"
        assert result.output_text == "done and verified"
        assert result.log_path == tmp_path / "30_Skills" / "usage.jsonl"
        assert result.log_path.exists()

    def test_accepts_native_skill_id(self, tmp_path: Path) -> None:
        """M07/TD15: run_skill must accept the native SKILL.md identity, not
        only the impl-* namespace from the index."""
        _write_index(tmp_path, "impl-other")
        skill_dir = tmp_path / "30_Skills" / "skills" / "council"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: council\ndescription: Use when deciding\n---\n\n# Council\n",
            encoding="utf-8",
        )
        result = run_skill(
            skill_id="council",
            input_text="pick a path",
            output_text="decided",
            vault_root=tmp_path,
        )
        assert result.skill_id == "council"
        assert result.log_path.exists()

    def test_accepts_impl_alias_of_native_skill(self, tmp_path: Path) -> None:
        """The five moved skills keep their historical impl-* alias."""
        _write_index(tmp_path, "impl-other")
        skill_dir = tmp_path / "30_Skills" / "skills" / "council"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: council\ndescription: Use when deciding\n---\n\n# Council\n",
            encoding="utf-8",
        )
        result = run_skill(
            skill_id="impl-council",
            input_text="pick a path",
            output_text="decided",
            vault_root=tmp_path,
        )
        assert result.skill_id == "impl-council"
        assert result.log_path.exists()

    def test_no_scoring_artifacts_are_written(self, tmp_path: Path) -> None:
        """Judgment retired 2026-08-03: no eval reports, no proposals."""
        _write_index(tmp_path, "impl-x")
        run_skill(
            skill_id="impl-x",
            input_text="do stuff",
            output_text="I assumed so and also changed the helper wrapper",
            vault_root=tmp_path,
        )
        assert not (tmp_path / "30_Skills" / "evals").exists()
        assert list((tmp_path / "30_Skills").glob("proposal_*.md")) == []
        assert list((tmp_path / "30_Skills").glob("eval_*.md")) == []


class TestRunSkillPreconditions:
    def test_empty_skill_id_raises_value_error(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-real")
        with pytest.raises(ValueError, match="non-empty"):
            run_skill(
                skill_id="",
                input_text="x",
                output_text="y",
                vault_root=tmp_path,
            )
        assert not (tmp_path / "30_Skills" / "usage.jsonl").exists()

    def test_missing_index_raises_file_not_found(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="skills-index.md not found"):
            run_skill(
                skill_id="impl-anything",
                input_text="x",
                output_text="y",
                vault_root=tmp_path,
            )
        assert not (tmp_path / "30_Skills" / "usage.jsonl").exists()

    def test_unregistered_skill_raises_before_write(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-real")
        with pytest.raises(SkillNotFoundError, match="not in the capability catalog"):
            run_skill(
                skill_id="impl-fake",
                input_text="x",
                output_text="y",
                vault_root=tmp_path,
            )
        assert not (tmp_path / "30_Skills" / "usage.jsonl").exists()

    def test_index_ignores_non_impl_wikilinks(self, tmp_path: Path) -> None:
        index_dir = tmp_path / "30_Skills"
        index_dir.mkdir(parents=True, exist_ok=True)
        (index_dir / "skills-index.md").write_text(
            "# Index\n- [[spec-skill-loop]]\n- [[impl-real]]\n", encoding="utf-8"
        )
        with pytest.raises(SkillNotFoundError):
            run_skill(
                skill_id="spec-skill-loop",
                input_text="x",
                output_text="y",
                vault_root=tmp_path,
            )


class TestRunSkillLogFailure:
    def test_oserror_is_wrapped_as_log_write_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_index(tmp_path, "impl-real")

        def boom(**kwargs: object) -> dict:
            raise OSError("disk full")

        monkeypatch.setattr("src.run_skill.log_skill_usage", boom)
        with pytest.raises(LogWriteError, match="Failed to write usage log"):
            run_skill(
                skill_id="impl-real",
                input_text="x",
                output_text="y",
                vault_root=tmp_path,
            )

    def test_log_write_error_chains_original_oserror(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_index(tmp_path, "impl-real")

        def boom(**kwargs: object) -> dict:
            raise OSError("disk full")

        monkeypatch.setattr("src.run_skill.log_skill_usage", boom)
        with pytest.raises(LogWriteError) as exc:
            run_skill(
                skill_id="impl-real",
                input_text="x",
                output_text="y",
                vault_root=tmp_path,
            )
        assert isinstance(exc.value.__cause__, OSError)


class TestResolveCriteria:
    def test_criteria_from_frontmatter(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-fm")
        _write_impl(
            tmp_path,
            "impl-fm",
            "---\ntitle: X\nevaluation_criteria: must be idempotent\n---\n\nbody\n",
        )
        result = run_skill(
            skill_id="impl-fm",
            input_text="x",
            output_text="y",
            vault_root=tmp_path,
        )
        assert result.criteria == "must be idempotent"

    def test_criteria_from_markdown_section(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-md")
        _write_impl(
            tmp_path,
            "impl-md",
            "# Impl\n\n## Evaluation criteria\nmust never clobber\n\n## Other\nx\n",
        )
        result = run_skill(
            skill_id="impl-md",
            input_text="x",
            output_text="y",
            vault_root=tmp_path,
        )
        assert result.criteria == "must never clobber"

    def test_frontmatter_wins_over_section(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-both")
        _write_impl(
            tmp_path,
            "impl-both",
            "---\nevaluation_criteria: from-frontmatter\n---\n\n"
            "## Evaluation criteria\nfrom-section\n",
        )
        result = run_skill(
            skill_id="impl-both",
            input_text="x",
            output_text="y",
            vault_root=tmp_path,
        )
        assert result.criteria == "from-frontmatter"

    def test_no_impl_note_gives_none(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-bare")
        result = run_skill(
            skill_id="impl-bare",
            input_text="x",
            output_text="y",
            vault_root=tmp_path,
        )
        assert result.criteria is None


class TestHistoryQuality:
    """Pattern extraction learns from failures -- the log must be able to hold them."""

    def test_result_defaults_to_success(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-d")
        run_skill(
            skill_id="impl-d", input_text="x", output_text="y", vault_root=tmp_path
        )
        assert _read_log(tmp_path)[0]["result"] == {"status": "success"}

    @pytest.mark.parametrize("outcome", ["success", "partial", "failure"])
    def test_result_is_recorded(self, tmp_path: Path, outcome: str) -> None:
        _write_index(tmp_path, "impl-r")
        run_skill(
            skill_id="impl-r",
            input_text="x",
            output_text="y",
            vault_root=tmp_path,
            result=outcome,
        )
        assert _read_log(tmp_path)[0]["result"] == {"status": outcome}

    def test_invalid_result_propagates_value_error(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-bad")
        with pytest.raises(ValueError):
            run_skill(
                skill_id="impl-bad",
                input_text="x",
                output_text="y",
                vault_root=tmp_path,
                result="not-a-valid-outcome",
            )

    def test_context_is_recorded(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-c")
        run_skill(
            skill_id="impl-c",
            input_text="x",
            output_text="y",
            vault_root=tmp_path,
            context="ran during the v0 assembly block",
        )
        assert (
            _read_log(tmp_path)[0]["payload"]["context"]
            == "ran during the v0 assembly block"
        )


class TestSideEffects:
    def test_one_jsonl_line_appended_per_call(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-append")
        for _ in range(3):
            run_skill(
                skill_id="impl-append",
                input_text="x",
                output_text="y",
                vault_root=tmp_path,
            )
        assert len(_read_log(tmp_path)) == 3

    def test_logged_entry_round_trips_the_inputs(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-rt")
        run_skill(
            skill_id="impl-rt",
            input_text="the exact input",
            output_text="the exact output",
            vault_root=tmp_path,
        )
        entry = _read_log(tmp_path)[0]
        assert entry["payload"]["skill"] == "impl-rt"
        assert entry["payload"]["input_sha256"] == content_sha256("the exact input")
        assert entry["payload"]["output_sha256"] == content_sha256("the exact output")

    def test_session_id_passes_through_to_the_log(self, tmp_path: Path) -> None:
        _write_index(tmp_path, "impl-sess")
        run_skill(
            skill_id="impl-sess",
            input_text="x",
            output_text="y",
            vault_root=tmp_path,
            session_id="sess-run-1",
        )
        entry = _read_log(tmp_path)[0]
        assert entry["session_id"] == "sess-run-1"

    def test_retired_modules_are_not_imported(self) -> None:
        """Judgment modules are gone; only real imports count, not prose."""
        import ast

        import src.run_skill as mod

        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)

        assert not any("skill_evaluator" in m for m in imported)
        assert not any("skill_improver" in m for m in imported)
        assert "src.skill_logger" in imported
