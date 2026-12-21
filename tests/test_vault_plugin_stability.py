"""Automated vault stability tests against Obsidian/AI plugin writes (D040).

Proves three invariants without needing an interactive Obsidian GUI session:
1. The versioned ``vault/.gitignore`` covers every known plugin directory
   (independently of local ``.git/info/exclude``).
2. Simulating live plugin writes in an isolated git repo with that ``.gitignore``
   keeps ``git status --porcelain`` clean and prevents ``snapshot_vault`` from
   sweeping plugin files into history.
3. ``write_note`` rejects every plugin directory family.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from src.vault_git_snapshot import snapshot_vault
from src.write_note import write_note

ROOT = Path(__file__).resolve().parents[1]
REAL_VAULT_GITIGNORE = ROOT / "vault" / ".gitignore"

PLUGIN_PROBE_PATHS = (
    ".obsidian/app.json",
    ".copilot/model-catalog-cache.json",
    ".opencode/skills/copilot-fetch-x/SKILL.md",
    "copilot/skills/obsidian-bases/SKILL.md",
    ".claudian/state.json",
    ".claude/settings.local.json",
    ".smart-env/embeddings.json",
    "Claude_Sessions/session.json",
    ".frankenbrain/tmp.jsonl",
)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )


def _init_vault_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    vault = repo / "vault"
    (vault / "00_System").mkdir(parents=True)
    shutil.copy2(REAL_VAULT_GITIGNORE, vault / ".gitignore")
    (vault / "00_System" / "note.md").write_text("# Note\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "add", "vault/.gitignore", "vault/00_System/note.md")
    _git(repo, "commit", "-q", "-m", "init")
    return vault


def test_versioned_vault_gitignore_ignores_all_plugin_families(tmp_path: Path):
    vault = _init_vault_repo(tmp_path)
    repo = vault.parent
    for rel in PLUGIN_PROBE_PATHS:
        proc = subprocess.run(
            ["git", "check-ignore", "-v", "--", f"vault/{rel}"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"vault/{rel} not ignored by versioned .gitignore"
        assert "vault/.gitignore:" in proc.stdout


def test_simulated_obsidian_plugin_writes_keep_git_status_clean_and_out_of_snapshot(
    tmp_path: Path,
):
    vault = _init_vault_repo(tmp_path)
    repo = vault.parent

    # Simulate live Obsidian/Copilot/Smart Connections/OpenCode plugin writes.
    for rel in PLUGIN_PROBE_PATHS:
        target = vault / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"plugin": true}\n', encoding="utf-8")

    assert _git(repo, "status", "--porcelain", "--", "vault/").stdout == ""

    head_before = _git(repo, "rev-parse", "HEAD").stdout.strip()
    snap = snapshot_vault(vault, "D040 stability probe")
    head_after = _git(repo, "rev-parse", "HEAD").stdout.strip()
    assert snap.files_changed == 0
    assert head_after == head_before
    assert _git(repo, "status", "--porcelain", "--", "vault/").stdout == ""


@pytest.mark.parametrize(
    "rel",
    (
        ".obsidian/injected.md",
        ".copilot/injected.md",
        ".opencode/injected.md",
        "copilot/skills/injected.md",
        ".claudian/injected.md",
        ".claude/injected.md",
        ".smart-env/injected.md",
    ),
)
def test_write_note_rejects_obsidian_plugin_directories(tmp_path: Path, rel: str):
    vault = _init_vault_repo(tmp_path)
    with pytest.raises(ValueError):
        write_note(vault, rel, "# blocked\n")
    assert not (vault / rel).exists()


def test_copilot_readme_exception_remains_writable_and_trackable(tmp_path: Path):
    vault = _init_vault_repo(tmp_path)
    repo = vault.parent
    written = write_note(vault, "copilot/README.md", "# Copilot README\n")
    assert written.is_file()
    proc = subprocess.run(
        ["git", "check-ignore", "-q", "--", "vault/copilot/README.md"],
        cwd=repo,
        check=False,
    )
    assert proc.returncode == 1
    assert (
        "vault/copilot/README.md"
        in _git(repo, "status", "--porcelain", "-uall", "--", "vault/").stdout
    )
