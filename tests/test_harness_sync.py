from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src import harness_sync


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def _make_core(root: Path) -> Path:
    files = {
        "README.md": "# Core\n",
        "LICENSE": "MIT\n",
        "SETUP.md": "setup\n",
        "AGENT.md": "agent\n",
        "AGENTS.md": "agents\n",
        "CLAUDE.md": "claude\n",
        "GEMINI.md": "gemini\n",
        "bootstrap.sh": "#!/bin/sh\n",
        "src/bridge.py": "value = 1\n",
        "tests/test_bridge.py": "def test_bridge(): pass\n",
        ".claude-plugin/plugin.json": "{}\n",
        "vault/30_Skills/skills/demo/SKILL.md": "skill\n",
        "vault/30_Skills/agents/demo.md": "agent\n",
        ".gitignore": "*.pyc\n",
        "vault/.gitignore": "local.md\n",
        "requirements.txt": "pytest\n",
        ".env.example": "EXAMPLE=1\n",
        ".env.skills.example": "EXAMPLE=1\n",
        "config/delegate.example.toml": "example = true\n",
        "docs/TEAMMATE-SETUP.md": "portable setup\n",
        "docs/MIGRATION-FROM-CORE.md": "migration\n",
        "hooks/pre-commit": "#!/bin/sh\n",
        "githooks/pre-push": "#!/bin/sh\n",
        ".codex-plugin/plugin.json": "{}\n",
        "templates/vault/Welcome.md": "hello\n",
        "vault/00_System/private.md": "private\n",
        "vault/20_Checkpoints/private.md": "private\n",
        "config/delegate.toml": "private = true\n",
        ".env": "SECRET=value\n",
        ".env.skills": "SECRET=value\n",
        ".frankenbrain/state.json": "{}\n",
    }
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    return root


def test_build_plan_includes_portable_extras_and_excludes_private(tmp_path: Path):
    core = _make_core(tmp_path / "core")

    plan = harness_sync.build_sync_plan(core)
    dests = {item.dest for item in plan}

    assert "hooks/pre-commit" in dests
    assert "githooks/pre-push" in dests
    assert "vault/Welcome.md" in dests
    assert "vault/30_Skills/skills/demo/SKILL.md" in dests
    assert not any(path.startswith("vault/00_System/") for path in dests)
    assert not any(path.startswith("vault/20_Checkpoints/") for path in dests)
    assert not {"config/delegate.toml", ".env", ".env.skills"} & dests
    assert not any(path.startswith(".frankenbrain/") for path in dests)


def test_dry_run_reports_changes_without_writing(tmp_path: Path, monkeypatch):
    core = _make_core(tmp_path / "core")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    (mirror / ".git").mkdir()
    monkeypatch.setattr(harness_sync, "validate_whitelist", lambda _: [])

    result = harness_sync.sync_to_mirror(core, mirror, dry_run=True)

    assert result["added"] > 0
    assert result["total"] == result["added"]
    assert list(mirror.iterdir()) == [mirror / ".git"]


def test_sync_updates_removes_stale_tracked_and_preserves_git(
    tmp_path: Path, monkeypatch
):
    core = _make_core(tmp_path / "core")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    _git(mirror, "init", "-q")
    (mirror / "obsolete.txt").write_text("old\n", encoding="utf-8")
    (mirror / "README.md").write_text("old\n", encoding="utf-8")
    _git(mirror, "add", "-A")
    subprocess.run(
        [
            "git",
            "-C",
            str(mirror),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    git_marker = mirror / ".git" / "HEAD"
    before_head = git_marker.read_text(encoding="utf-8")
    monkeypatch.setattr(harness_sync, "validate_whitelist", lambda _: [])

    result = harness_sync.sync_to_mirror(core, mirror)

    assert result["updated"] >= 1
    assert result["removed"] == 1
    assert not (mirror / "obsolete.txt").exists()
    assert (mirror / "README.md").read_text(encoding="utf-8") == "# Core\n"
    assert git_marker.read_text(encoding="utf-8") == before_head


def test_sync_fails_closed_on_whitelist_findings(tmp_path: Path, monkeypatch):
    core = _make_core(tmp_path / "core")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    monkeypatch.setattr(harness_sync, "validate_whitelist", lambda _: ["bad"])

    with pytest.raises(ValueError, match="bad"):
        harness_sync.sync_to_mirror(core, mirror)
    assert list(mirror.iterdir()) == []


def test_cli_aborts_commit_when_privacy_scan_finds_issue(tmp_path: Path, monkeypatch):
    core = _make_core(tmp_path / "core")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    monkeypatch.setattr(harness_sync, "validate_whitelist", lambda _: [])
    monkeypatch.setattr(
        harness_sync.privacy_guard,
        "scan_repo",
        lambda _: ([object()], 0),
    )

    code = harness_sync.main(
        ["--core", str(core), "--mirror", str(mirror), "--commit", "publish"]
    )

    assert code == 1
    assert not list(mirror.glob(".git/refs/heads/*"))
