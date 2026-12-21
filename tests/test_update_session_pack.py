"""Tests for src/update_session_pack.py -- pure build + IO update."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from src.update_session_pack import (
    _read_checkpoint_title,
    build_session_pack,
    main,
    update_session_pack,
)
from src.vault_git_snapshot import VaultSnapshotError


class TestBuildSessionPack:
    def test_full_content(self) -> None:
        content = build_session_pack(
            checkpoint_title="Checkpoint 2026-06-01",
            checkpoint_name="2026-06-01-skill-loop",
            files_touched=[
                "- **Feature**: created `src/foo.py`",
                "  - 254 tests passing",
            ],
            open_questions=["- Next step?"],
            test_count=254,
            black_clean=True,
            black_files=36,
        )
        assert "title: Session Pack" in content
        assert "**Feature**: created `src/foo.py`" in content
        assert "- Next step?" in content
        assert "**254 passed, 0 failures**" in content
        assert "[[2026-06-01-skill-loop]]" in content
        assert "clean (36 files)" in content

    def test_black_not_clean(self) -> None:
        content = build_session_pack(
            checkpoint_title="C",
            checkpoint_name="c",
            files_touched=["- x"],
            open_questions=["- y"],
            test_count=100,
            black_clean=False,
            black_files=2,
        )
        assert "would reformat 2 file(s)" in content

    def test_empty_lists_placeholder(self) -> None:
        content = build_session_pack(
            checkpoint_title="C",
            checkpoint_name="c",
            files_touched=[],
            open_questions=[],
            test_count=0,
        )
        assert "- _none_" in content

    def test_bare_lines_become_list_items(self) -> None:
        """Bare lines must not collapse into a run-on paragraph."""
        content = build_session_pack(
            checkpoint_title="C",
            checkpoint_name="c",
            files_touched=["src/foo.py -- created", "src/bar.py -- edited"],
            open_questions=["Is this settled?"],
            test_count=1,
        )
        assert "- src/foo.py -- created\n- src/bar.py -- edited" in content
        assert "- Is this settled?" in content

    def test_existing_markers_preserved(self) -> None:
        """A caller that already numbered or bulleted its lines keeps them."""
        content = build_session_pack(
            checkpoint_title="C",
            checkpoint_name="c",
            files_touched=["- already bulleted", "  - nested child"],
            open_questions=["1. first", "2) second", "* starred"],
            test_count=1,
        )
        assert "- already bulleted\n  - nested child" in content
        assert "1. first\n2) second\n* starred" in content
        assert "- 1. first" not in content
        assert "- - already bulleted" not in content


class TestReadCheckpointTitle:
    def test_extracts_title(self, tmp_path: Path) -> None:
        p = tmp_path / "chk.md"
        p.write_text(
            "---\ntitle: My Checkpoint\ntags: [checkpoint]\n---\n\n# Body\n",
            encoding="utf-8",
        )
        assert _read_checkpoint_title(p) == "My Checkpoint"

    def test_fallback_to_stem(self, tmp_path: Path) -> None:
        p = tmp_path / "no-frontmatter.md"
        p.write_text("Just text\n", encoding="utf-8")
        assert _read_checkpoint_title(p) == "no-frontmatter"

    def test_missing_title_field(self, tmp_path: Path) -> None:
        p = tmp_path / "c.md"
        p.write_text("---\ntags: [x]\n---\n# C\n", encoding="utf-8")
        assert _read_checkpoint_title(p) == "c"


class TestUpdateSessionPack:
    def _vault(self, tmp_path: Path) -> Path:
        vault = tmp_path / "vault"
        (vault / "20_Checkpoints").mkdir(parents=True)
        chk = vault / "20_Checkpoints" / "my-checkpoint.md"
        chk.write_text(
            "---\ntitle: My Checkpoint\ntags: [checkpoint]\n---\n\nBody\n",
            encoding="utf-8",
        )
        return vault

    def test_creates_session_pack(self, tmp_path: Path) -> None:
        vault = self._vault(tmp_path)
        path = update_session_pack(
            vault, "my-checkpoint", ["- x"], ["- y"], test_count=254
        )
        assert path.exists()
        assert path.name == "session-pack.md"
        content = path.read_text(encoding="utf-8")
        assert "[[my-checkpoint]]" in content
        assert "- x" in content
        assert "- y" in content
        assert "254 passed" in content

    def test_overwrites_in_place(self, tmp_path: Path) -> None:
        vault = self._vault(tmp_path)
        p1 = update_session_pack(vault, "my-checkpoint", ["- v1"], [], test_count=100)
        p2 = update_session_pack(vault, "my-checkpoint", ["- v2"], [], test_count=200)
        assert p1 == p2
        assert "v2" in p2.read_text(encoding="utf-8")

    def test_missing_checkpoint_raises(self, tmp_path: Path) -> None:
        vault = tmp_path / "vault"
        (vault / "20_Checkpoints").mkdir(parents=True)
        with pytest.raises(FileNotFoundError):
            update_session_pack(vault, "nonexistent", ["- x"], [], test_count=0)

    def test_path_escape_raises(self, tmp_path: Path) -> None:
        vault = tmp_path / "vault"
        vault.mkdir()
        with pytest.raises(ValueError, match="Path escape"):
            update_session_pack(vault, "../../etc/passwd", ["- x"], [], test_count=0)

    def test_snapshot_true_creates_git(self, tmp_path: Path) -> None:
        vault = self._vault(tmp_path)
        update_session_pack(
            vault, "my-checkpoint", ["- x"], [], test_count=1, snapshot=True
        )
        assert (vault / ".git").exists()

    def test_snapshot_in_monorepo_preserves_staged_core(self, tmp_path: Path) -> None:
        vault = self._vault(tmp_path)
        root = tmp_path
        core = root / "README.md"
        core.write_text("before\n", encoding="utf-8")

        def git(*args: str) -> str:
            env = {
                **os.environ,
                "GIT_AUTHOR_NAME": "Test",
                "GIT_AUTHOR_EMAIL": "test@localhost",
                "GIT_COMMITTER_NAME": "Test",
                "GIT_COMMITTER_EMAIL": "test@localhost",
            }
            return subprocess.run(
                ["git", *args],
                cwd=root,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init")
        git("add", "README.md", "vault")
        git("commit", "-m", "initial")
        core.write_text("after\n", encoding="utf-8")
        git("add", "README.md")

        update_session_pack(
            vault, "my-checkpoint", ["- x"], [], test_count=1, snapshot=True
        )

        assert not (vault / ".git").exists()
        assert git("show", "--pretty=format:", "--name-only", "HEAD").splitlines() == [
            "vault/.gitignore",
            "vault/00_System/session-pack.md",
        ]
        assert git("diff", "--cached", "--name-only") == "README.md"

    def test_snapshot_reports_ignored_personal_pack(
        self, tmp_path: Path, capsys: pytest.CaptureFixture
    ) -> None:
        vault = self._vault(tmp_path)
        root = tmp_path
        (vault / ".gitignore").write_text(
            "00_System/session-pack.md\n", encoding="utf-8"
        )
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@localhost",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@localhost",
        }
        subprocess.run(["git", "init", "-q"], cwd=root, env=env, check=True)
        subprocess.run(["git", "add", "vault"], cwd=root, env=env, check=True)
        subprocess.run(
            ["git", "commit", "-q", "-m", "initial"], cwd=root, env=env, check=True
        )
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

        update_session_pack(
            vault, "my-checkpoint", ["- x"], [], test_count=1, snapshot=True
        )

        assert (
            "snapshot omitido: rutas ignoradas por .gitignore (notas personales locales)"
            in capsys.readouterr().out
        )
        assert (
            subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=root,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            == head
        )

    def test_snapshot_skips_untracked_files_not_written_by_bridge(
        self, tmp_path: Path
    ) -> None:
        """D059: plugin files and other untracked vault files stay out."""
        vault = self._vault(tmp_path)
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@localhost",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@localhost",
        }

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", *args],
                cwd=tmp_path,
                env=env,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init")
        git("add", "vault")
        git("commit", "-m", "initial")
        plugin = vault / ".obsidian" / "plugins" / "x" / "data.json"
        plugin.parent.mkdir(parents=True)
        plugin.write_text("{}", encoding="utf-8")
        (vault / "stray.md").write_text("stray\n", encoding="utf-8")

        update_session_pack(
            vault, "my-checkpoint", ["- x"], [], test_count=1, snapshot=True
        )

        committed = git("show", "--pretty=format:", "--name-only", "HEAD").splitlines()
        assert "vault/00_System/session-pack.md" in committed
        assert "vault/stray.md" not in committed
        assert not any(".obsidian" in name for name in committed)

    def test_snapshot_false_no_git(self, tmp_path: Path) -> None:
        vault = self._vault(tmp_path)
        update_session_pack(
            vault, "my-checkpoint", ["- x"], [], test_count=1, snapshot=False
        )
        assert not (vault / ".git").exists()

    def test_snapshot_default_no_git(self, tmp_path: Path) -> None:
        vault = self._vault(tmp_path)
        update_session_pack(vault, "my-checkpoint", ["- x"], [], test_count=1)
        assert not (vault / ".git").exists()

    def test_snapshot_error_propagates(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        vault = self._vault(tmp_path)
        monkeypatch.setenv("PATH", "")
        with pytest.raises(VaultSnapshotError):
            update_session_pack(
                vault, "my-checkpoint", ["- x"], [], test_count=1, snapshot=True
            )

    def test_main_cli(self, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
        vault = tmp_path / "vault"
        (vault / "20_Checkpoints").mkdir(parents=True)
        chk = vault / "20_Checkpoints" / "c.md"
        chk.write_text("---\ntitle: C\n---\n", encoding="utf-8")
        main(
            [
                "--checkpoint",
                "c",
                "--files-touched",
                "- x",
                "--test-count",
                "10",
                "--vault",
                str(vault),
            ]
        )
        out = capsys.readouterr().out
        assert "Updated:" in out
        assert (vault / "00_System" / "session-pack.md").exists()

    def test_telemetry_applied_carries_session_ids(self, tmp_path: Path) -> None:
        vault = self._vault(tmp_path)
        telemetry = tmp_path / "telemetry.jsonl"
        update_session_pack(
            vault,
            "my-checkpoint",
            ["- x"],
            ["- y"],
            test_count=1,
            telemetry_path=telemetry,
            session_id="ses-1",
            run_id="run-1",
        )
        lines = telemetry.read_text(encoding="utf-8").splitlines()
        applied = [
            json.loads(line)
            for line in lines
            if json.loads(line)["event_type"] == "vault_write_applied"
        ]
        assert len(applied) == 1
        assert applied[0]["session_id"] == "ses-1"
        assert applied[0]["run_id"] == "run-1"
