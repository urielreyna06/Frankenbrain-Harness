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
    _git(mirror, "init", "-q")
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


@pytest.mark.parametrize("status", [1, 2])
def test_secrets_gate_blocks_mirror_commit(tmp_path, monkeypatch, status):
    from src import secrets_gate

    core = _make_core(tmp_path / "core")
    mirror = tmp_path / "mirror"
    _git(tmp_path, "init", "-q", str(mirror))
    monkeypatch.setattr(harness_sync, "validate_whitelist", lambda _: [])
    monkeypatch.setattr(harness_sync.privacy_guard, "scan_repo", lambda _: ([], 1))

    def reject(args):
        assert args == ["--tracked", "--root", str(mirror)]
        assert _git(mirror, "ls-files")
        return status

    monkeypatch.setattr(secrets_gate, "main", reject)
    assert (
        harness_sync.main(
            ["--core", str(core), "--mirror", str(mirror), "--commit", "publish"]
        )
        == 1
    )
    assert not _git(mirror, "branch", "--list")


def test_harness_readme_links_resolve_in_mirror():
    import re

    core = Path(__file__).resolve().parents[1]
    plan = {item.dest for item in harness_sync.build_sync_plan(core)}
    source = core / "docs/README-HARNESS.md"
    readme = (source if source.exists() else core / "README.md").read_text(
        encoding="utf-8"
    )
    assert 'src="assets/banner.svg"' in readme
    for link in re.findall(r'(?:src="|\]\()([^")]+)', readme):
        if not link.startswith(("https://", "#")):
            assert link.split("#")[0] in plan


@pytest.fixture
def failing_sync(tmp_path, monkeypatch):
    core = _make_core(tmp_path / "core")
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    _git(mirror, "init", "-q")
    (mirror / "obsolete.txt").write_text("keep me\n", encoding="utf-8")
    _git(mirror, "add", "-A")
    git_calls = []
    monkeypatch.setattr(
        harness_sync, "_git", lambda *args, **kwargs: git_calls.append(args)
    )
    monkeypatch.setattr(harness_sync, "validate_whitelist", lambda _: [])
    monkeypatch.setattr(harness_sync.privacy_guard, "scan_repo", lambda _: ([], 0))
    monkeypatch.setattr(harness_sync.secrets_gate, "main", lambda _: 0)
    return core, mirror, git_calls


@pytest.mark.parametrize(
    "failed_repo, occurrence",
    [("core", 1), ("core", 2), ("mirror", 1), ("mirror", 2)],
)
def test_cli_aborts_on_ls_files_failure(
    failing_sync, monkeypatch, capsys, failed_repo, occurrence
):
    core, mirror, git_calls = failing_sync
    failed_root = core if failed_repo == "core" else mirror
    run = subprocess.run
    calls = 0

    def fail_ls_files(args, **kwargs):
        nonlocal calls
        if args == ["git", "-C", str(failed_root), "ls-files"]:
            calls += 1
            if calls == occurrence:
                return subprocess.CompletedProcess(
                    args, 128, "", "fatal: broken " + "x" * 2000
                )
        return run(args, **kwargs)

    monkeypatch.setattr(harness_sync.subprocess, "run", fail_ls_files)

    code = harness_sync.main(
        ["--core", str(core), "--mirror", str(mirror), "--commit", "publish", "--push"]
    )

    assert code == 1
    assert git_calls == []
    assert (mirror / "obsolete.txt").read_text(encoding="utf-8") == "keep me\n"
    error = capsys.readouterr().err
    assert "128" in error and "fatal: broken" in error
    assert len(error) < 1500


@pytest.mark.parametrize("occurrence", [1, 2])
def test_cli_aborts_on_empty_plan_with_tracked_mirror(
    failing_sync, monkeypatch, capsys, occurrence
):
    core, mirror, git_calls = failing_sync
    build_plan = harness_sync.build_sync_plan
    calls = 0

    def empty_plan(root):
        nonlocal calls
        calls += 1
        return [] if calls == occurrence else build_plan(root)

    monkeypatch.setattr(harness_sync, "build_sync_plan", empty_plan)

    code = harness_sync.main(
        ["--core", str(core), "--mirror", str(mirror), "--commit", "publish", "--push"]
    )

    assert code != 0
    assert git_calls == []
    assert (mirror / "obsolete.txt").read_text(encoding="utf-8") == "keep me\n"
    assert "empty" in capsys.readouterr().err
