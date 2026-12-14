"""U-KUE-01: Kaizen Unit Entrypoint tests.

Covers src/kaizen_unit_entrypoint.py. The SPEC creation is stubbed via
monkeypatch so no file is written and no vault is touched.
"""

from pathlib import Path

from src import kaizen_unit_entrypoint as kue


def _stub_ids(monkeypatch):
    monkeypatch.setattr(kue, "_new_ids", lambda: ("ses_fixed", "run_fixed"))


def test_entrypoint_calls_generate_spec_and_prints_command(tmp_path, monkeypatch):
    fake_spec = tmp_path / "U-ABC_my-unit.md"

    def fake_generate_spec(*args, **kwargs):
        return fake_spec

    monkeypatch.setattr(kue, "generate_spec", fake_generate_spec)
    _stub_ids(monkeypatch)

    spec_path, session_id, run_id, command_str = kue.build_unit_plan(
        task_id="U-ABC",
        title="My Unit",
        area="docs",
        vault=Path("/mnt/a/Obsidian/LLM_Workspace"),
        output_dir=tmp_path,
    )

    assert spec_path == fake_spec
    assert session_id == "ses_fixed"
    assert run_id == "run_fixed"
    assert "python3 -m src.kaizen_session_runner" in command_str
    assert "--session-id ses_fixed" in command_str
    assert "--run-id run_fixed" in command_str
    assert "--update-session-pack" in command_str
    assert str(fake_spec) in command_str
    assert "U-ABC" in command_str


def test_command_str_is_shell_safe_enough(tmp_path, monkeypatch):
    fake_spec = tmp_path / "U-ABC_my-unit.md"

    def fake_generate_spec(*args, **kwargs):
        return fake_spec

    monkeypatch.setattr(kue, "generate_spec", fake_generate_spec)
    _stub_ids(monkeypatch)

    _, _, _, command_str = kue.build_unit_plan(
        task_id="U-ABC",
        title="My Unit",
        area="docs",
        vault=Path("/mnt/a/Obsidian/LLM_Workspace"),
        output_dir=tmp_path,
    )

    assert "`" not in command_str
    assert "<N>" not in command_str
    assert f"'{fake_spec}" in command_str


def test_dry_run_does_not_call_generate_spec(tmp_path, monkeypatch):
    calls = []

    def fake_generate_spec(*args, **kwargs):
        calls.append(args)
        return tmp_path / "x.md"

    monkeypatch.setattr(kue, "generate_spec", fake_generate_spec)
    _stub_ids(monkeypatch)

    spec_path, session_id, run_id, command_str = kue.build_unit_plan(
        task_id="U-ABC",
        title="Spec Generator",
        area=None,
        vault=Path("/mnt/a/Obsidian/LLM_Workspace"),
        output_dir=tmp_path,
        dry_run=True,
    )

    assert calls == []
    assert spec_path == tmp_path / "U-ABC_spec-generator.md"
    assert session_id == "ses_fixed"
    assert run_id == "run_fixed"
    assert "python3 -m src.kaizen_session_runner" in command_str
    assert "--update-session-pack" in command_str


def test_cli_exits_nonzero_on_generate_spec_error(tmp_path, monkeypatch):
    def failing_generate_spec(*args, **kwargs):
        raise FileExistsError("Spec already exists")

    monkeypatch.setattr(kue, "generate_spec", failing_generate_spec)

    code = kue.run_from_args(
        [
            "--id",
            "U-ABC",
            "--title",
            "My Unit",
            "--output-dir",
            str(tmp_path),
        ]
    )

    assert code != 0
