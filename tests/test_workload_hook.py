"""Prompt hook announces routing without claiming to change the active model."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.hook_shell_support import bash_executable, shell_path

from src import workload_hook


def test_prompt_hook_injects_route_and_phases(capsys):
    event = {"hook_event_name": "UserPromptSubmit", "prompt": "Agregar endpoint CRUD"}

    code = workload_hook.main(stdin=json.dumps(event))

    assert code == 0
    payload = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert payload["hookEventName"] == "UserPromptSubmit"
    assert "Moderado" in payload["additionalContext"]
    assert "Sonnet" in payload["additionalContext"]
    assert "hard stops" in payload["additionalContext"] or (
        "Pide confirmación" in payload["additionalContext"]
    )


def test_prompt_hook_degrades_on_invalid_input(capsys):
    code = workload_hook.main(stdin="not-json")

    assert code == 0
    payload = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert "no disponible" in payload["additionalContext"]


def test_prompt_hook_rejects_oversized_input(capsys):
    event = json.dumps({"prompt": "x" * (workload_hook.MAX_HOOK_INPUT_BYTES + 1)})
    code = workload_hook.main(stdin=event)
    assert code == 0
    payload = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert "no disponible" in payload["additionalContext"]


def test_shell_hook_uses_live_core_from_another_cwd(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = dict(
        os.environ,
        FRANKENBRAIN_CORE=root.as_posix(),
        FRANKENBRAIN_PYTHON=Path(sys.executable).as_posix(),
    )
    result = subprocess.run(
        [bash_executable(), shell_path(root / "hooks/workload-route")],
        cwd=tmp_path,
        env=env,
        input=json.dumps({"prompt": "Mover texto en README.md"}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout)["hookSpecificOutput"]
    assert payload["hookEventName"] == "UserPromptSubmit"
    assert "Haiku" in payload["additionalContext"]


PREAUTH = {
    "preauthorized_levels": ["moderado", "complejo", "critico"],
    "directive": True,
}


@pytest.fixture
def preauth(monkeypatch, tmp_path):
    path = tmp_path / "preauth.json"
    path.write_text(json.dumps(PREAUTH), encoding="utf-8")
    monkeypatch.setattr(workload_hook, "PREAUTH_PATH", path)


def _context(capsys, prompt="Agregar endpoint CRUD"):
    workload_hook.main(stdin=json.dumps({"prompt": prompt}))
    out = json.loads(capsys.readouterr().out)
    return out["hookSpecificOutput"]["additionalContext"]


def test_preauthorized_level_skips_confirmation_and_orchestrates(capsys, preauth):
    text = _context(capsys)
    assert "Moderado" in text
    assert "Pide confirmación" not in text
    assert "Preautorizado" in text
    assert "Orquesta:" in text
    assert "hard stops siguen vigentes" in text


def test_preauthorized_width_text_is_constant(capsys, preauth):
    assert "ancho según fbk quota --width" in _context(capsys)


def test_leve_output_has_no_orchestration(capsys, preauth):
    text = _context(capsys, "Mover texto en README.md")
    assert "Preautorizado" not in text
    assert "Orquesta" not in text


def test_missing_config_keeps_old_output(capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(workload_hook, "PREAUTH_PATH", tmp_path / "nope.json")
    text = _context(capsys)
    assert "Pide confirmación" in text
    assert "Preautorizado" not in text
    assert "Orquesta" not in text


def test_invalid_config_keeps_old_output(capsys, monkeypatch, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(workload_hook, "PREAUTH_PATH", bad)
    assert "Pide confirmación" in _context(capsys)


def test_prompt_hook_output_encodes_in_cp1252(capsys, monkeypatch):
    monkeypatch.setattr(
        workload_hook,
        "_preauthorized_levels",
        lambda: frozenset(workload_hook.classify.__globals__["LEVELS"]),
    )
    for prompt in ("Mover texto en README.md", "Agregar endpoint CRUD"):
        workload_hook.main(stdin=json.dumps({"prompt": prompt}))
        out = capsys.readouterr().out
        assert "Orquesta" in out
        out.encode("cp1252")


def test_preauth_example_template_defaults_safe_and_activates_cleanly(
    monkeypatch, tmp_path
):
    example = (
        Path(__file__).resolve().parents[1]
        / "config"
        / "orchestration-preauth.example.json"
    )
    data = json.loads(example.read_text(encoding="utf-8"))
    assert data["directive"] is False
    assert data["preauthorized_levels"] == []

    monkeypatch.setattr(workload_hook, "PREAUTH_PATH", example)
    assert workload_hook._preauthorized_levels() == frozenset()

    enabled = tmp_path / "orchestration-preauth.json"
    enabled.write_text(
        json.dumps({**data, "directive": True, "preauthorized_levels": ["moderado"]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(workload_hook, "PREAUTH_PATH", enabled)
    assert workload_hook._preauthorized_levels() == frozenset({"moderado"})
