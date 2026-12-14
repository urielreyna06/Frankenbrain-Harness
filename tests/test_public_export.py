"""T17: public export whitelist + dry-run tests (tmp_path only).

Covers src/public_export.py. The dry-run must never write, publish, or
rewrite history; private memory must never appear in the export plan.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from src.public_export import (
    PRIVATE_MEMORY,
    PUBLIC_WHITELIST,
    export_dry_run,
    plan_export,
    validate_whitelist,
)


def _make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "core"
    (root / "src").mkdir(parents=True)
    (root / "src" / "bridge.py").write_text("x = 1\n", encoding="utf-8")
    (root / "README.md").write_text("# Core\n", encoding="utf-8")
    (root / ".claude-plugin").mkdir()
    (root / ".claude-plugin" / "plugin.json").write_text("{}", encoding="utf-8")
    (root / "vault" / "30_Skills" / "skills" / "demo").mkdir(parents=True)
    (root / "vault" / "30_Skills" / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: demo\n---\n", encoding="utf-8"
    )
    (root / "vault" / "30_Skills" / "agents").mkdir(parents=True)
    (root / "vault" / "30_Skills" / "agents" / "coder.md").write_text(
        "---\nname: coder\ndescription: coder\n---\n", encoding="utf-8"
    )
    (root / "vault" / "20_Checkpoints").mkdir(parents=True)
    (root / "vault" / "20_Checkpoints" / "private.md").write_text(
        "private memory\n", encoding="utf-8"
    )
    (root / "vault" / "00_System").mkdir(parents=True)
    (root / "vault" / "00_System" / "backlog.md").write_text(
        "private\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-q",
            "-m",
            "init",
        ],
        check=True,
        capture_output=True,
    )
    return root


def test_plan_export_includes_whitelist(tmp_path: Path) -> None:
    root = _make_repo(tmp_path)
    dests = {item.dest for item in plan_export(root)}
    assert "README.md" in dests
    assert "src/bridge.py" in dests
    assert ".claude-plugin/plugin.json" in dests
    assert "vault/30_Skills/skills/demo/SKILL.md" in dests
    assert "vault/30_Skills/agents/coder.md" in dests


def test_plan_export_excludes_private_memory(tmp_path: Path) -> None:
    root = _make_repo(tmp_path)
    dests = {item.dest for item in plan_export(root)}
    assert "vault/20_Checkpoints/private.md" not in dests
    assert "vault/00_System/backlog.md" not in dests
    assert not any(d.startswith("vault/20_Checkpoints/") for d in dests)
    assert not any(d.startswith("vault/00_System/") for d in dests)


def test_plan_export_deterministic(tmp_path: Path) -> None:
    root = _make_repo(tmp_path)
    assert plan_export(root) == plan_export(root)


def test_validate_whitelist_missing_entry(tmp_path: Path) -> None:
    root = _make_repo(tmp_path)
    findings = validate_whitelist(root)
    assert any("SETUP.md" in f for f in findings)


def test_validate_whitelist_flags_private_overlap(tmp_path: Path, monkeypatch) -> None:
    root = _make_repo(tmp_path)
    monkeypatch.setattr(
        "src.public_export.PUBLIC_WHITELIST",
        PUBLIC_WHITELIST + ("vault/00_System/",),
    )
    findings = validate_whitelist(root)
    assert any("00_System" in f for f in findings)


def test_validate_whitelist_license_finding(tmp_path: Path) -> None:
    root = _make_repo(tmp_path)
    findings = validate_whitelist(root)
    assert any("LICENSE" in f for f in findings)


def test_export_dry_run_writes_nothing(tmp_path: Path, capsys) -> None:
    root = _make_repo(tmp_path)
    before = sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )
    code = export_dry_run(root)
    after = sorted(
        p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
    )
    assert before == after
    assert code == 1  # findings (missing entries + no LICENSE) -> not ready
    out = capsys.readouterr().out
    assert "would be exported" in out
    assert "vault/20_Checkpoints/private.md" not in out
