"""The documented session-close step 3 must actually commit something.

`30_Skills/skills/using-vault-bridges/SKILL.md` lists `vault_git_snapshot
[--message "msg"]` as a CLI, and names it step 3 of closing a session: "commit
the memory layer". The module had no CLI at all. `python -m
src.vault_git_snapshot` therefore ran, did nothing, and **exited 0** -- so
every session that closed "correctly" per the skill left the vault
uncommitted, and the success code said otherwise.

That is not a documentation bug with a cosmetic fix. It is the mechanism behind
a real symptom: `00_System/session-pack.md` carried an uncommitted U-SR-01
update from 2026-08-07 that nobody noticed, because the step meant to commit it
reported success without running.

A step that fails silently is worse than a step that is missing: the missing
one gets noticed.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.vault_git_snapshot import main


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "00_System").mkdir(parents=True)
    (vault / "00_System" / "n.md").write_text("x\n", encoding="utf-8")
    return vault


def _porcelain(vault: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(vault), "status", "--porcelain"],
        capture_output=True,
        text=True,
    ).stdout.strip()


class TestCliActuallyCommits:
    def test_leaves_the_vault_clean(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)

        main(["--vault", str(vault), "--message", "first snapshot"])

        assert _porcelain(vault) == ""

    def test_reports_what_it_did(self, tmp_path: Path, capsys) -> None:
        vault = _vault(tmp_path)

        main(["--vault", str(vault), "--message", "first snapshot"])

        out = capsys.readouterr().out
        assert out.strip(), "a silent success is what this unit exists to prevent"

    def test_uses_the_given_message(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)

        main(["--vault", str(vault), "--message", "a distinctive message"])

        log = subprocess.run(
            ["git", "-C", str(vault), "log", "-1", "--format=%s"],
            capture_output=True,
            text=True,
        ).stdout
        assert "a distinctive message" in log


class TestNothingToCommit:
    def test_second_run_is_not_an_error(self, tmp_path: Path, capsys) -> None:
        vault = _vault(tmp_path)
        main(["--vault", str(vault), "--message", "first"])

        main(["--vault", str(vault), "--message", "second"])

        assert _porcelain(vault) == ""
        assert capsys.readouterr().out.strip()


class TestMissingVaultIsLoud:
    def test_absent_vault_exits_non_zero(self, tmp_path: Path) -> None:
        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(tmp_path / "nope"), "--message", "m"])

        assert exc.value.code != 0
