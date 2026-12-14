from pathlib import Path

from src import measurable_gate as mg


def _skill(vault: Path, name: str, description: str) -> None:
    d = vault / "30_Skills" / "skills" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\nbody\n",
        encoding="utf-8",
    )


def _note(vault: Path, rel: str, text: str) -> None:
    p = vault / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _valid_vault(tmp_path: Path) -> Path:
    _skill(tmp_path, "pdf-forms", "fill pdf forms and extract pdf text")
    _note(tmp_path, "00_System/a.md", "see [[b]]\n")
    _note(tmp_path, "00_System/b.md", "leaf\n")
    return tmp_path


def test_valid_fixture_passes(tmp_path, capsys):
    vault = _valid_vault(tmp_path)
    code = mg.main(["--vault", str(vault)])
    out = capsys.readouterr().out
    assert code == 0
    assert "skill_router   PASS" in out and "vault_graph    PASS" in out


def test_invalid_fixture_fails(tmp_path, capsys):
    vault = _valid_vault(tmp_path)
    _skill(vault, "no-desc", "")
    _note(vault, "00_System/c.md", "broken [[missing]]\n")
    code = mg.main(["--vault", str(vault)])
    out = capsys.readouterr().out
    assert code == 1
    assert "skill_router   FAIL" in out and "vault_graph    FAIL" in out


def test_empty_corpus_is_not_measurable(tmp_path, capsys):
    code = mg.main(["--vault", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 2
    assert out.count("NO_MEDIBLE") == 2
    assert "PASS" not in out


def test_broken_falsifier_fails():
    always_true = mg.run_gate("x", [1], lambda _i: True, 1, 0)
    assert always_true.status == mg.FAIL
    never_true = mg.run_gate("x", [1], lambda _i: False, 1, 0)
    assert never_true.status == mg.FAIL


def test_exit_code_matches_status():
    p = mg.GateResult("a", mg.PASS)
    f = mg.GateResult("b", mg.FAIL)
    n = mg.GateResult("c", mg.NO_MEDIBLE)
    assert mg.exit_code([p]) == 0
    assert mg.exit_code([p, n]) == 2
    assert mg.exit_code([p, n, f]) == 1
