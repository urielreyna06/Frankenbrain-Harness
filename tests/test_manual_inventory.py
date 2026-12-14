"""Source-backed inventory rendering and CLI checks."""

from __future__ import annotations

import json
from pathlib import Path

from src.manual_inventory import main, render_inventory


def _piece(piece_id: str, kind: str, pin: str) -> dict:
    return {
        "id": piece_id,
        "kind": kind,
        "source": {"repo": "example|upstream", "pin": pin, "license": "MIT"},
        "harvest": {"local_path": "local/path", "status": "pinned"},
        "provenance_gap": False,
    }


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    vault = tmp_path / "vault"
    core = tmp_path / "core"
    plugins = tmp_path / "plugins.json"
    _write_json(
        vault / "10_Specs/arquitectura/harvest-manifest.json",
        {
            "schema_version": "1",
            "pieces": [
                _piece("missing", "plugin", "2.0"),
                _piece("everything-claude-code", "plugin", "1.10.0 (sha=abc)"),
                _piece("plain", "plugin", "1.0"),
                _piece("skill-one", "skill", "abc"),
            ],
        },
    )
    (vault / "30_Skills/skills/skill-one").mkdir(parents=True)
    (vault / "30_Skills/skills/skill-one/SKILL.md").write_text("# Skill\n")
    (vault / "30_Skills/agents").mkdir(parents=True)
    (vault / "30_Skills/agents/agent-one.md").write_text("# Agent\n")
    _write_json(
        core / "hooks/hooks.json",
        {
            "hooks": {
                "SessionStart": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "${CLAUDE_PLUGIN_ROOT}/bin/run|safe",
                                "timeout": 12,
                            }
                        ]
                    }
                ]
            }
        },
    )
    refresh = core / "docs/harvest/refresh"
    refresh.mkdir(parents=True)
    (refresh / "d001.md").write_text(
        "# D001 — Revisión upstream alpha\n\n## Veredicto\n\nAdapt: porque sí\n",
        encoding="utf-8",
    )
    (refresh / "d002.md").write_text(
        "# D002 — Revisión upstream beta\n\n"
        "## Veredicto (Integrate / Adapt / Reference / Skip) y por qué\n\n"
        "Reference. texto\n",
        encoding="utf-8",
    )
    spec = core / "specs/001-example/spec.md"
    spec.parent.mkdir(parents=True)
    spec.write_text(
        "# Feature Specification: Example|feature\n\n**Status**: Draft  \n",
        encoding="utf-8",
    )
    _write_json(
        plugins,
        {
            "version": 2,
            "plugins": {
                "ecc@market": [{"version": "1.10.0"}],
                "plain@market": [{"version": "1.1"}],
            },
        },
    )
    return vault, core, plugins


def test_render_inventory_is_deterministic_and_escapes_cells(tmp_path: Path) -> None:
    vault, core, plugins = _fixture(tmp_path)
    first = render_inventory(vault, core, plugins)
    assert first == render_inventory(vault, core, plugins)
    assert "example\\|upstream" in first
    assert "Example\\|feature" in first
    assert "${CLAUDE_PLUGIN_ROOT}/bin/run\\|safe" in first
    assert "| everything-claude-code | plugin |" in first
    assert "| 1.10.0 (sha=abc) | 1.10.0 |" in first
    assert "| plain | plugin |" in first
    assert "| 1.0 | DRIFT (1.1) |" in first
    assert "| missing | plugin |" in first
    assert "| 2.0 | no instalado |" in first
    assert "| skill-one | skill |" in first
    assert "| agent-one | agent |" in first
    assert "| D001 | alpha | Adapt |" in first
    assert "| D002 | beta | Reference |" in first
    assert "| 001-example | Example\\|feature | Draft |" in first
    assert "## Jerarquía del plugin\n\n```mermaid\nflowchart TD" in first
    assert "- DRIFT: 1" in first


def test_unknown_verdict_and_missing_plugins_file(tmp_path: Path) -> None:
    vault, core, plugins = _fixture(tmp_path)
    review = core / "docs/harvest/refresh/d002.md"
    review.write_text(
        "# D002 — Revisión upstream beta\n## Veredicto\nUnknown.\n", encoding="utf-8"
    )
    plugins.unlink()
    output = render_inventory(vault, core, plugins)
    assert "| D002 | beta | ? |" in output
    assert "Plugins instalados: archivo ausente" in output
    assert "| 1.0 | no instalado |" in output


def test_plugin_matches_its_original_name_as_well_as_alias(tmp_path: Path) -> None:
    vault, core, plugins = _fixture(tmp_path)
    data = json.loads(plugins.read_text(encoding="utf-8"))
    data["plugins"]["everything-claude-code@market"] = data["plugins"].pop("ecc@market")
    _write_json(plugins, data)
    output = render_inventory(vault, core, plugins)
    assert "| 1.10.0 (sha=abc) | 1.10.0 |" in output


def test_write_then_check_and_stale_pin(tmp_path: Path, capsys) -> None:
    vault, core, plugins = _fixture(tmp_path)
    args = ["--vault", str(vault), "--core", str(core), "--plugins-json", str(plugins)]
    assert main([*args, "--write"]) == 0
    note = vault / "00_Frankenbrain/10_INVENTARIO.md"
    assert note.is_file()
    assert "Written: " in capsys.readouterr().out
    assert main([*args, "--check"]) == 0
    manifest = vault / "10_Specs/arquitectura/harvest-manifest.json"
    data = json.loads(manifest.read_text())
    data["pieces"][0]["source"]["pin"] = "3.0"
    _write_json(manifest, data)
    assert main([*args, "--check"]) == 1
    assert "STALE: ## Piezas cosechadas" in capsys.readouterr().out


def test_check_reports_missing_note(tmp_path: Path, capsys) -> None:
    vault, core, plugins = _fixture(tmp_path)
    assert (
        main(
            [
                "--vault",
                str(vault),
                "--core",
                str(core),
                "--plugins-json",
                str(plugins),
                "--check",
            ]
        )
        == 1
    )
    assert capsys.readouterr().out == "MISSING: 00_Frankenbrain/10_INVENTARIO.md\n"


def test_check_reports_changed_header(tmp_path: Path, capsys) -> None:
    vault, core, plugins = _fixture(tmp_path)
    args = ["--vault", str(vault), "--core", str(core), "--plugins-json", str(plugins)]
    assert main([*args, "--write"]) == 0
    capsys.readouterr()
    note = vault / "00_Frankenbrain/10_INVENTARIO.md"
    note.write_text(
        note.read_text().replace("title: Inventario generado", "title: viejo")
    )
    assert main([*args, "--check"]) == 1
    assert "STALE: # Inventario generado" in capsys.readouterr().out
