import os
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

import src.skills_install as skills_install
from src.skills_install import (
    InvalidSkillError,
    discover_skills,
    install_skills,
    main,
    plan_links,
)


def _make_skill(vault: Path, name: str, *, fm_name: str | None = None) -> Path:
    d = vault / "30_Skills" / "skills" / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {fm_name or name}\ndescription: Use when testing {name}\n---\n\n"
        f"# {name}\n",
        encoding="utf-8",
    )
    return d


class TestDiscoverSkills:
    def test_no_skills_dir_returns_empty(self, tmp_path: Path) -> None:
        assert discover_skills(tmp_path) == []

    def test_discovers_and_sorts(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "zebra")
        _make_skill(tmp_path, "alpha")
        assert [s.name for s in discover_skills(tmp_path)] == ["alpha", "zebra"]

    def test_ignores_dirs_without_manifest(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "real")
        (tmp_path / "30_Skills" / "skills" / "empty").mkdir(parents=True)
        assert [s.name for s in discover_skills(tmp_path)] == ["real"]

    def test_ignores_loose_files(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "real")
        (tmp_path / "30_Skills" / "skills" / "README.md").write_text("x", "utf-8")
        assert [s.name for s in discover_skills(tmp_path)] == ["real"]

    @pytest.mark.parametrize("missing", ["name", "description"])
    def test_missing_required_key_raises(self, tmp_path: Path, missing: str) -> None:
        d = tmp_path / "30_Skills" / "skills" / "broken"
        d.mkdir(parents=True)
        keys = {"name": "broken", "description": "Use when x"}
        del keys[missing]
        fm = "\n".join(f"{k}: {v}" for k, v in keys.items())
        (d / "SKILL.md").write_text(f"---\n{fm}\n---\n\n# broken\n", encoding="utf-8")
        with pytest.raises(InvalidSkillError, match=missing):
            discover_skills(tmp_path)

    def test_name_must_match_directory(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "on-disk", fm_name="in-frontmatter")
        with pytest.raises(InvalidSkillError, match="does not match"):
            discover_skills(tmp_path)

    def test_no_frontmatter_raises(self, tmp_path: Path) -> None:
        d = tmp_path / "30_Skills" / "skills" / "plain"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text("# plain\n", encoding="utf-8")
        with pytest.raises(InvalidSkillError):
            discover_skills(tmp_path)

    def test_indented_keys_are_not_treated_as_top_level(self, tmp_path: Path) -> None:
        d = tmp_path / "30_Skills" / "skills" / "nested"
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\nname: nested\ndescription: Use when nesting\n"
            "dependencies:\n  - [[spec-x]]\n---\n\n# nested\n",
            encoding="utf-8",
        )
        assert [s.name for s in discover_skills(tmp_path)] == ["nested"]


class TestPlanLinks:
    def test_plans_one_link_per_skill_per_target(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        _make_skill(tmp_path, "b")
        t1, t2 = tmp_path / "t1", tmp_path / "t2"
        plans = plan_links(discover_skills(tmp_path), (t1, t2))
        assert len(plans) == 4
        assert all(p.action == "create" for p in plans)

    def test_plan_writes_nothing(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        plan_links(discover_skills(tmp_path), (target,))
        assert not target.exists()

    @pytest.mark.usefixtures("require_symlinks")
    def test_existing_correct_link_is_recognised(self, tmp_path: Path) -> None:
        src = _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        target.mkdir()
        (target / "a").symlink_to(src, target_is_directory=True)
        plans = plan_links(discover_skills(tmp_path), (target,))
        assert plans[0].action == "already-correct"

    def test_foreign_directory_is_a_conflict(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        (target / "a").mkdir(parents=True)
        plans = plan_links(discover_skills(tmp_path), (target,))
        assert plans[0].action == "conflict"

    @pytest.mark.usefixtures("require_symlinks")
    def test_symlink_elsewhere_is_a_conflict(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        other = tmp_path / "somewhere-else"
        other.mkdir()
        target = tmp_path / "t"
        target.mkdir()
        (target / "a").symlink_to(other, target_is_directory=True)
        plans = plan_links(discover_skills(tmp_path), (target,))
        assert plans[0].action == "conflict"


class TestPlanLinksKeysOffLinkName:
    """plan_links must build target paths from ``link_name``, not ``name``.

    Every fixture above is skill-shaped, where the two are identical -- that's
    why a real bug (plan_links read ``.name``, so agents linked as bare
    ``coder`` instead of ``coder.md``) passed every existing test before it
    shipped. These tests use a shape that is neither Skill nor Agent, so they
    pin the general contract instead of re-proving one concrete case.
    """

    @dataclass(frozen=True)
    class _FakeLinkable:
        name: str
        path: Path
        link_name: str

    def test_target_path_uses_link_name_not_name(self, tmp_path: Path) -> None:
        src = tmp_path / "src-thing"
        src.mkdir()
        item = self._FakeLinkable(name="thing", path=src, link_name="thing.suffix")
        target = tmp_path / "t"
        plans = plan_links([item], (target,))  # type: ignore[arg-type]
        assert plans[0].target == target / "thing.suffix"
        assert plans[0].target != target / item.name

    def test_mixed_shapes_in_one_call_each_keep_their_own_link_name(
        self, tmp_path: Path
    ) -> None:
        bare_src = tmp_path / "bare-src"
        bare_src.mkdir()
        dotted_src = tmp_path / "dotted-src"
        dotted_src.mkdir()
        bare = self._FakeLinkable(name="a", path=bare_src, link_name="a")
        dotted = self._FakeLinkable(name="a", path=dotted_src, link_name="a.md")
        target = tmp_path / "t"
        plans = plan_links([bare, dotted], (target,))  # type: ignore[arg-type]
        assert {p.target for p in plans} == {target / "a", target / "a.md"}


class TestInstallSkills:
    @pytest.mark.usefixtures("require_symlinks")
    def test_creates_symlinks(self, tmp_path: Path) -> None:
        src = _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        install_skills(tmp_path, (target,))
        link = target / "a"
        assert link.is_symlink()
        assert link.resolve() == src.resolve()
        assert (link / "SKILL.md").is_file()

    @pytest.mark.usefixtures("require_symlinks")
    def test_creates_missing_target_parent(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "deep" / "nested" / "skills"
        install_skills(tmp_path, (target,))
        assert (target / "a").is_symlink()

    def test_dry_run_changes_nothing(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        plans = install_skills(tmp_path, (target,), dry_run=True)
        assert plans[0].action == "create"
        assert not target.exists()

    @pytest.mark.usefixtures("require_symlinks")
    def test_is_idempotent(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        install_skills(tmp_path, (target,))
        plans = install_skills(tmp_path, (target,))
        assert plans[0].action == "already-correct"
        assert (target / "a").is_symlink()

    def test_foreign_directory_is_never_destroyed(self, tmp_path: Path) -> None:
        """Refuse to delete skills this bridge does not own -- even with --force."""
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        foreign = target / "a"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("someone else's skill", encoding="utf-8")
        install_skills(tmp_path, (target,), force=True)
        assert not foreign.is_symlink()
        assert (foreign / "SKILL.md").read_text(encoding="utf-8") == (
            "someone else's skill"
        )

    @pytest.mark.usefixtures("require_symlinks")
    def test_conflicting_symlink_survives_without_force(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        other = tmp_path / "elsewhere"
        other.mkdir()
        target = tmp_path / "t"
        target.mkdir()
        (target / "a").symlink_to(other, target_is_directory=True)
        install_skills(tmp_path, (target,))
        assert (target / "a").resolve() == other.resolve()

    @pytest.mark.usefixtures("require_symlinks")
    def test_force_replaces_conflicting_symlink(self, tmp_path: Path) -> None:
        src = _make_skill(tmp_path, "a")
        other = tmp_path / "elsewhere"
        other.mkdir()
        target = tmp_path / "t"
        target.mkdir()
        (target / "a").symlink_to(other, target_is_directory=True)
        install_skills(tmp_path, (target,), force=True)
        assert (target / "a").resolve() == src.resolve()

    def test_empty_vault_is_a_noop(self, tmp_path: Path) -> None:
        target = tmp_path / "t"
        assert install_skills(tmp_path, (target,)) == []
        assert not target.exists()


class TestCli:
    def test_requires_vault(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("VAULT_ROOT", raising=False)
        with pytest.raises(SystemExit) as exc:
            main([])
        assert exc.value.code == 1
        assert "VAULT_ROOT" in capsys.readouterr().err

    @pytest.mark.usefixtures("require_symlinks")
    def test_uses_env_var(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        monkeypatch.setenv("VAULT_ROOT", str(tmp_path))
        main(["--target", str(target)])
        assert "create" in capsys.readouterr().out
        assert (target / "a").is_symlink()

    def test_dry_run_reports_without_linking(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        main(["--vault", str(tmp_path), "--target", str(target), "--dry-run"])
        assert "create" in capsys.readouterr().out
        assert not target.exists()

    def test_invalid_skill_exits_one(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _make_skill(tmp_path, "mismatch", fm_name="other")
        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path), "--target", str(tmp_path / "t")])
        assert exc.value.code == 1
        assert "does not match" in capsys.readouterr().err

    def test_reports_no_skills(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        main(["--vault", str(tmp_path), "--target", str(tmp_path / "t")])
        assert "No skills found" in capsys.readouterr().out

    def test_conflicts_are_reported_on_stderr(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        (target / "a").mkdir(parents=True)
        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path), "--target", str(target)])
        assert exc.value.code == 1
        assert "conflict" in capsys.readouterr().err

    @pytest.mark.usefixtures("require_symlinks")
    def test_force_resolves_symlink_conflict_in_cli(self, tmp_path: Path) -> None:
        source = _make_skill(tmp_path, "a")
        other = tmp_path / "old"
        other.mkdir()
        target = tmp_path / "t"
        target.mkdir()
        (target / "a").symlink_to(other, target_is_directory=True)

        main(["--vault", str(tmp_path), "--target", str(target), "--force"])

        assert (target / "a").resolve() == source.resolve()

    def test_force_still_fails_for_real_directory(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        (target / "a").mkdir(parents=True)

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path), "--target", str(target), "--force"])

        assert exc.value.code == 1
        assert (target / "a").is_dir()


def _deny_symlinks(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(*args: object, **kwargs: object) -> None:
        error = OSError("privilege")
        error.winerror = 1314  # type: ignore[attr-defined]
        raise error

    monkeypatch.setattr(os, "symlink", denied)


def _fake_junction_backend(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Stand in for ``_winapi.CreateJunction`` backed by the real one if present."""
    calls: list[tuple[str, str]] = []
    real_symlink = os.symlink
    real_create = (
        skills_install._winapi.CreateJunction
        if skills_install._winapi is not None
        else None
    )

    def fake_create_junction(src: str, dst: str) -> None:
        calls.append((src, dst))
        if real_create is not None:
            real_create(src, dst)
        else:
            real_symlink(src, dst, target_is_directory=True)

    if skills_install._winapi is None:
        fake = SimpleNamespace(CreateJunction=fake_create_junction)
        monkeypatch.setattr(skills_install, "_winapi", fake)
    else:
        monkeypatch.setattr(
            skills_install._winapi, "CreateJunction", fake_create_junction
        )
    return calls


class TestJunctionFallback:
    def test_winerror_1314_falls_back_to_junction(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        src = _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        calls = _fake_junction_backend(monkeypatch)
        _deny_symlinks(monkeypatch)

        plans = install_skills(tmp_path, (target,))

        assert calls == [(str(src), str(target / "a"))]
        assert plans[0].link_kind == "junction"
        assert (target / "a").resolve() == src.resolve()
        assert ((target / "a") / "SKILL.md").is_file()

    def test_fallback_is_idempotent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        calls = _fake_junction_backend(monkeypatch)
        _deny_symlinks(monkeypatch)

        install_skills(tmp_path, (target,))
        plans = install_skills(tmp_path, (target,))

        assert plans[0].action == "already-correct"
        assert len(calls) == 1

    def test_dry_run_reports_would_create_junction(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        calls = _fake_junction_backend(monkeypatch)
        _deny_symlinks(monkeypatch)
        if os.name != "nt":
            monkeypatch.setattr(skills_install, "_symlinks_available", lambda: False)

        plans = install_skills(tmp_path, (target,), dry_run=True)
        assert plans[0].link_kind == "junction"
        main(["--vault", str(tmp_path), "--target", str(target), "--dry-run"])
        assert "would create junction" in capsys.readouterr().out
        assert calls == []
        assert not target.exists()

    def test_cli_reports_junction_kind(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        _fake_junction_backend(monkeypatch)
        _deny_symlinks(monkeypatch)

        main(["--vault", str(tmp_path), "--target", str(target)])

        assert "create junction" in capsys.readouterr().out

    def test_privilege_message_when_junction_unavailable(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _make_skill(tmp_path, "example")
        _deny_symlinks(monkeypatch)
        monkeypatch.setattr(skills_install, "_winapi", None)

        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path), "--target", str(tmp_path / "runtime")])
        assert exc.value.code == 1
        assert "Modo Desarrollador" in capsys.readouterr().err


@pytest.mark.skipif(
    os.name != "nt" or skills_install._winapi is None,
    reason="real directory junctions require Windows",
)
class TestRealJunctions:
    def _make_junction(self, src: Path, link: Path) -> None:
        assert skills_install._winapi is not None
        skills_install._winapi.CreateJunction(str(src), str(link))

    def test_existing_correct_junction_is_already_correct(self, tmp_path: Path) -> None:
        src = _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        target.mkdir()
        link = target / "a"
        self._make_junction(src, link)
        try:
            plans = plan_links(discover_skills(tmp_path), (target,))
            assert plans[0].action == "already-correct"
            assert plans[0].link_kind == "junction"
            plans = install_skills(tmp_path, (target,))
            assert plans[0].action == "already-correct"
        finally:
            os.rmdir(link)

    def test_junction_elsewhere_is_a_conflict(self, tmp_path: Path) -> None:
        _make_skill(tmp_path, "a")
        other = tmp_path / "somewhere-else"
        other.mkdir()
        target = tmp_path / "t"
        target.mkdir()
        link = target / "a"
        self._make_junction(other, link)
        try:
            plans = plan_links(discover_skills(tmp_path), (target,))
            assert plans[0].action == "conflict"
            assert plans[0].link_kind == "junction"
            install_skills(tmp_path, (target,))
            assert os.path.realpath(link) == os.path.realpath(other)
        finally:
            os.rmdir(link)

    def test_force_replaces_conflicting_junction(self, tmp_path: Path) -> None:
        src = _make_skill(tmp_path, "a")
        other = tmp_path / "somewhere-else"
        other.mkdir()
        (other / "marker.txt").write_text("keep me", encoding="utf-8")
        target = tmp_path / "t"
        target.mkdir()
        link = target / "a"
        self._make_junction(other, link)

        install_skills(tmp_path, (target,), force=True)

        assert os.path.realpath(link) == os.path.realpath(src)
        assert (other / "marker.txt").read_text(encoding="utf-8") == "keep me"
        # tmp cleanup must not follow the replacement link into the source.
        if skills_install._is_link(link):
            skills_install._remove_link(link)

    def test_real_junction_created_and_idempotent(self, tmp_path: Path) -> None:
        src = _make_skill(tmp_path, "a")
        target = tmp_path / "t"
        link = target / "a"
        install_skills(tmp_path, (target,))
        try:
            assert (link / "SKILL.md").is_file()
            assert os.path.realpath(link) == os.path.realpath(src)
            plans = install_skills(tmp_path, (target,))
            assert plans[0].action == "already-correct"
        finally:
            if skills_install._is_link(link):
                skills_install._remove_link(link)
