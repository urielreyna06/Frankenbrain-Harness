"""Workload routing must fail conservatively and preserve observed risk."""

import json

import pytest

from src import workload_router


@pytest.mark.parametrize(
    ("prompt", "files", "signals", "level"),
    [
        ("Mover botón 5px", 1, {"regression": "none"}, "trivial"),
        ("Corregir validación", 2, {"regression": "local"}, "leve"),
        ("Agregar endpoint CRUD", 4, {"design": "one"}, "moderado"),
        ("Refactor de auth", 8, {"data_infra": "sensitive"}, "complejo"),
        ("Migración DB en producción", 1, {"data_infra": "production"}, "critico"),
    ],
)
def test_highest_signal_selects_level(prompt, files, signals, level):
    route = workload_router.classify(prompt, files=files, signals=signals)
    assert route.level == level
    assert route.model in {"haiku", "sonnet", "opus"}


def test_unknown_scope_is_provisional_moderate():
    route = workload_router.classify("Arreglar esto")
    assert route.level == "moderado"
    assert route.provisional is True
    assert route.requires_confirmation is True


def test_override_cannot_lower_observed_security_risk():
    route = workload_router.classify("Cambiar permisos", files=1, override="trivial")
    assert route.level == "complejo"
    assert route.override == "trivial"


def test_override_can_raise_level():
    route = workload_router.classify("Mover texto", files=1, override="moderado")
    assert route.level == "moderado"


@pytest.mark.parametrize(
    "signals",
    [
        {"data_infra": "wrong"},
        {"unexpected": "value"},
        {"regression": 3},
        {"regression": []},
        [],
    ],
)
def test_invalid_signals_fail(signals):
    with pytest.raises(ValueError, match="signal"):
        workload_router.classify("Cambiar archivo", files=1, signals=signals)


def test_non_text_prompt_fails_cleanly():
    with pytest.raises(ValueError, match="prompt"):
        workload_router.classify(None)


def test_cli_reports_route_without_running_a_model(tmp_path, capsys):
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Agregar endpoint CRUD", encoding="utf-8")

    code = workload_router.main(
        ["--prompt-file", str(prompt), "--files", "4", "--signals", '{"design":"one"}']
    )

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["level"] == "moderado"
    assert payload["model"] == "sonnet"
    assert payload["phases"] == [0, 1, 2, 4, 5]
