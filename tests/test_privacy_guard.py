"""Tests for src.privacy_guard (Rules A, B, C, git-tracked-only scope, CLI)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from src import privacy_guard


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(
        ["git", "-C", str(repo), "init", "-q"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "dev@example.com"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Dev Example"],
        check=True,
        capture_output=True,
    )
    return repo


def _track(repo: Path, rel_path: str, content: str | bytes = "clean\n") -> Path:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        target.write_bytes(content)
    else:
        target.write_text(content, encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "-f", "--", rel_path],
        check=True,
        capture_output=True,
    )
    return target


def test_clean_repo_passes_and_reports_count(tmp_path: Path, capsys) -> None:
    repo = _init_git_repo(tmp_path)
    _track(repo, "README.md", "# Project\n")
    _track(repo, "config/delegate.example.toml", "model = 'example'\n")
    _track(repo, "vault/20_Checkpoints/README.md", "# Checkpoints\n")
    _track(repo, "vault/00_Frankenbrain/template.example.md", "# Example\n")
    _track(repo, "vault/copilot/README.md", "# Copilot\n")
    _track(repo, "vault/Dashboards/board.example.md", "# Dashboard\n")

    rc = privacy_guard.main(["--root", str(repo)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "OK: privacy-guard passed (6 tracked files checked)" in out


def test_untracked_files_are_never_flagged(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    _track(repo, "README.md", "clean\n")

    # Untracked blocked path + untracked PII path + untracked custom pattern
    (repo / "config").mkdir(parents=True)
    (repo / "config" / "delegate.toml").write_text(
        r"path = 'C:\Users\alice\secret'", encoding="utf-8"
    )
    (repo / "vault" / "20_Checkpoints").mkdir(parents=True)
    (repo / "vault" / "20_Checkpoints" / "2026-01-01_personal.md").write_text(
        "private note\n", encoding="utf-8"
    )

    findings, tracked_count = privacy_guard.scan_repo(repo)
    assert tracked_count == 1
    assert findings == []


def test_rule_a_blocks_delegate_toml_and_personal_vault_paths(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    blocked = [
        "config/delegate.toml",
        "vault/20_Checkpoints/2026-01-01_note.md",
        "vault/00_Frankenbrain/private-board.md",
        "vault/copilot/chat.md",
        "vault/Dashboards/personal.md",
        "vault/00_System/topicos2-context.md",
        "vault/00_System/claude-memory-export.md",
        "vault/00_System/active-projects.md",
        "vault/00_System/session-pack.md",
        "vault/00_System/repos-checklist.md",
        "vault/00_System/thermal-diagnosis.md",
        "vault/00_System/linux-migration.md",
        "vault/00_System/project-context.md",
        "vault/00_System/backlog.md",
        "vault/00_System/handoff-local-runtime.md",
        "vault/00_System/llm-skills-archive/old.md",
    ]
    for path in blocked:
        _track(repo, path, "content\n")

    findings, tracked_count = privacy_guard.scan_repo(repo)
    assert tracked_count == len(blocked)
    flagged_files = {f.file for f in findings if f.rule == "blocked-path"}
    assert flagged_files == set(blocked)


def test_rule_b_flags_windows_linux_and_wsl_paths_in_high_risk_surfaces(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path)
    _track(repo, "config/settings.json", '{"dir": "C:\\\\Users\\\\alice\\\\repo"}\n')
    _track(repo, ".claude/settings.local.json", 'root = "/home/bob/work"\n')
    _track(repo, ".opencode/config.toml", 'mount = "/mnt/c/dev"\n')
    _track(repo, "hooks/pre.sh", "echo C:\\Users\\carol\\bin\n")
    _track(repo, "vault/00_System/shared-guide.md", "See /home/dave/docs\n")
    _track(repo, "docs/TEAMMATE-SETUP.md", "Path: C:\\Users\\eve\\proj\n")
    _track(
        repo,
        "vault/30_Skills/skills/demo/SKILL.md",
        "Load C:\\Users\\alice\\.codex\\agents\\a.toml from /mnt/a or /home/bob/work\n",
    )
    _track(
        repo,
        "templates/vault/30_Skills/skills/demo/SKILL.md",
        "Bad path C:\\Users\\alice\\x and /mnt/c/dev\n",
    )
    _track(repo, ".env.skills.example", "OBSIDIAN_VAULT_PATH=/mnt/a/Obsidian/Vault\n")

    # Non-high-risk surface should not trigger Rule B
    _track(
        repo, "docs/unrelated.md", "Example C:\\Users\\frank\\proj and /home/gina/\n"
    )
    # WSL /mnt/[a-z]/ outside config/, .claude/, .opencode/ should not trigger Rule B
    _track(repo, "hooks/wsl-doc.sh", "# /mnt/d/example\n")
    # Placeholders should not trigger Rule B
    _track(
        repo,
        "config/placeholders.toml",
        'win = "C:\\Users\\<user>\\dev"\nenv = "C:\\Users\\%USERNAME%\\dev"\nlin = "/home/<user>/dev"\n',
    )

    findings, _ = privacy_guard.scan_repo(repo)
    got = {(f.file, f.rule) for f in findings}
    assert got == {
        ("config/settings.json", "windows-user-path"),
        (".claude/settings.local.json", "linux-user-path"),
        (".opencode/config.toml", "wsl-mount-path"),
        ("hooks/pre.sh", "windows-user-path"),
        ("vault/00_System/shared-guide.md", "linux-user-path"),
        ("docs/TEAMMATE-SETUP.md", "windows-user-path"),
        ("vault/30_Skills/skills/demo/SKILL.md", "windows-user-path"),
        ("vault/30_Skills/skills/demo/SKILL.md", "linux-user-path"),
        ("vault/30_Skills/skills/demo/SKILL.md", "wsl-mount-path"),
        ("templates/vault/30_Skills/skills/demo/SKILL.md", "windows-user-path"),
        ("templates/vault/30_Skills/skills/demo/SKILL.md", "wsl-mount-path"),
        (".env.skills.example", "wsl-mount-path"),
    }


def test_rule_c_local_denylist_scans_tracked_non_test_text_files(
    tmp_path: Path,
) -> None:
    repo = _init_git_repo(tmp_path)
    _track(repo, "src/example.py", 'AUTHOR = "SecretHandle99"\n')
    _track(repo, "tests/test_example.py", 'FIXTURE = "SecretHandle99"\n')
    _track(repo, "assets/icon.bin", b"\x00\x01SecretHandle99\xff")

    # Without .frankenbrain/privacy-patterns.local -> no-op
    findings_before, _ = privacy_guard.scan_repo(repo)
    assert findings_before == []

    # Create local denylist (untracked)
    denylist = repo / ".frankenbrain" / "privacy-patterns.local"
    denylist.parent.mkdir(parents=True, exist_ok=True)
    denylist.write_text(
        "# Local personal identifiers\n\n  secrethandle99  \n",
        encoding="utf-8",
    )

    findings_after, _ = privacy_guard.scan_repo(repo)
    assert len(findings_after) == 1
    assert findings_after[0].file == "src/example.py"
    assert findings_after[0].line == 1
    assert findings_after[0].rule == "local-denylist"
    assert "secrethandle99" not in findings_after[0].hint.lower()


def test_cli_json_and_nonzero_exit_on_findings(tmp_path: Path, capsys) -> None:
    repo = _init_git_repo(tmp_path)
    _track(repo, "config/delegate.toml", "x = 1\n")

    rc = privacy_guard.main(["--root", str(repo), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["ok"] is False
    assert payload["tracked_files"] == 1
    assert len(payload["findings"]) == 1
    assert payload["findings"][0]["file"] == "config/delegate.toml"
    assert payload["findings"][0]["rule"] == "blocked-path"


def test_cli_text_output_lists_file_rule_and_hint(tmp_path: Path, capsys) -> None:
    repo = _init_git_repo(tmp_path)
    _track(repo, "docs/TEAMMATE-SETUP.md", "Open /home/alice/repo\n")

    rc = privacy_guard.main(["--root", str(repo)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "docs/TEAMMATE-SETUP.md" in out
    assert "linux-user-path" in out


def test_non_git_directory_exits_two(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    rc = privacy_guard.main(["--root", str(tmp_path)])
    err = capsys.readouterr().err
    assert rc == 2
    assert "privacy-guard" in err
