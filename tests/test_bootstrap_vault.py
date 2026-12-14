"""Tests for src/bootstrap_vault.py (tmp_path only; never the real vault)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.bootstrap_vault import bootstrap_vault, main
from src.vault_structure import CANONICAL_FOLDERS, VaultRootError


class TestBootstrapVault:
    def test_creates_structure_on_empty_vault(self, tmp_path: Path) -> None:
        report, result = bootstrap_vault(tmp_path)
        for name in CANONICAL_FOLDERS:
            assert (tmp_path / name).is_dir()
        assert set(report.created_folders) == set(CANONICAL_FOLDERS)
        assert result.is_valid is True

    def test_validates_after_creation(self, tmp_path: Path) -> None:
        _, result = bootstrap_vault(tmp_path)
        assert result.is_valid is True
        assert result.missing_folders == ()
        assert result.collisions == ()
        assert result.manifest_ok is True

    def test_is_idempotent(self, tmp_path: Path) -> None:
        bootstrap_vault(tmp_path)
        report, result = bootstrap_vault(tmp_path)
        assert report.created_folders == ()
        assert set(report.existing_folders) == set(CANONICAL_FOLDERS)
        assert result.is_valid is True

    def test_raises_when_root_missing(self, tmp_path: Path) -> None:
        with pytest.raises(VaultRootError):
            bootstrap_vault(tmp_path / "does_not_exist")

    def test_raises_when_root_is_file(self, tmp_path: Path) -> None:
        target = tmp_path / "root_file"
        target.write_text("x", encoding="utf-8")
        with pytest.raises(VaultRootError):
            bootstrap_vault(target)

    def test_does_not_mutate_existing_files(self, tmp_path: Path) -> None:
        (tmp_path / "10_Specs").mkdir()
        note = tmp_path / "10_Specs" / "existing.md"
        note.write_text("original content", encoding="utf-8")
        bootstrap_vault(tmp_path)
        assert note.read_text(encoding="utf-8") == "original content"


class TestMain:
    def test_returns_zero_on_success(self, tmp_path: Path) -> None:
        assert main(["--vault", str(tmp_path)]) == 0
        assert (tmp_path / "00_System").is_dir()

    def test_returns_two_on_unusable_root(self, tmp_path: Path) -> None:
        assert main(["--vault", str(tmp_path / "does_not_exist")]) == 2
