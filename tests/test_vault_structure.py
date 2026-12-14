"""Tests for src/vault_structure.py (tmp_path only; never the real vault)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from src.vault_structure import (
    CANONICAL_FOLDERS,
    SCHEMA_VERSION,
    StructureReport,
    ValidationResult,
    VaultRootError,
    ensure_structure,
    main,
    validate_structure,
)


def _make_root(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    return root


def _manifest_path(root: Path) -> Path:
    return root / "00_System" / "vault_manifest.json"


class TestEnsure:
    def test_creates_all_canonical_folders(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        report = ensure_structure(root)
        for name in CANONICAL_FOLDERS:
            assert (root / name).is_dir()
        assert isinstance(report, StructureReport)
        assert set(report.created_folders) == set(CANONICAL_FOLDERS)
        assert report.existing_folders == ()
        assert report.manifest_written is True

    def test_is_idempotent(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        ensure_structure(root)
        first_manifest = _manifest_path(root).read_bytes()

        report = ensure_structure(root)

        assert _manifest_path(root).read_bytes() == first_manifest
        assert report.created_folders == ()
        assert set(report.existing_folders) == set(CANONICAL_FOLDERS)
        assert report.manifest_written is False

    def test_does_not_modify_preexisting_files(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        (root / "10_Specs").mkdir()
        note = root / "10_Specs" / "existing.md"
        note.write_text("original content", encoding="utf-8")

        ensure_structure(root)

        assert note.read_text(encoding="utf-8") == "original content"

    def test_raises_on_file_name_collision(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        (root / "00_System").write_text("not a folder", encoding="utf-8")
        with pytest.raises(VaultRootError):
            ensure_structure(root)

    def test_raises_when_root_missing(self, tmp_path: Path) -> None:
        with pytest.raises(VaultRootError):
            ensure_structure(tmp_path / "does_not_exist")

    def test_raises_when_root_is_file(self, tmp_path: Path) -> None:
        target = tmp_path / "root_file"
        target.write_text("x", encoding="utf-8")
        with pytest.raises(VaultRootError):
            ensure_structure(target)


class TestValidate:
    def test_passes_on_ensured_vault(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        ensure_structure(root)
        result = validate_structure(root)
        assert isinstance(result, ValidationResult)
        assert result.is_valid is True
        assert result.missing_folders == ()
        assert result.collisions == ()
        assert result.manifest_ok is True

    def test_detects_missing_folder(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        ensure_structure(root)
        shutil.rmtree(root / "30_Skills")

        result = validate_structure(root)

        assert result.is_valid is False
        assert "30_Skills" in result.missing_folders

    def test_detects_file_vs_folder_collision(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        for name in CANONICAL_FOLDERS:
            if name != "30_Skills":
                (root / name).mkdir()
        (root / "30_Skills").write_text("file in folder slot", encoding="utf-8")

        result = validate_structure(root)

        assert result.is_valid is False
        assert "30_Skills" in result.collisions

    def test_detects_missing_manifest(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        ensure_structure(root)
        _manifest_path(root).unlink()

        result = validate_structure(root)

        assert result.manifest_ok is False
        assert result.is_valid is False

    def test_raises_when_root_missing(self, tmp_path: Path) -> None:
        with pytest.raises(VaultRootError):
            validate_structure(tmp_path / "does_not_exist")

    def test_raises_when_root_is_file(self, tmp_path: Path) -> None:
        target = tmp_path / "root_file"
        target.write_text("x", encoding="utf-8")
        with pytest.raises(VaultRootError):
            validate_structure(target)


class TestManifest:
    def test_manifest_well_formed_and_matches(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        ensure_structure(root)
        data = json.loads(_manifest_path(root).read_text(encoding="utf-8"))
        assert data["schema_version"] == SCHEMA_VERSION
        assert data["canonical_folders"] == list(CANONICAL_FOLDERS)
        assert "minimal_frontmatter_keys" in data

    def test_spec_is_written(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        ensure_structure(root)
        spec = root / "00_System" / "VAULT_SPEC.md"
        assert spec.is_file()
        assert spec.read_text(encoding="utf-8").strip() != ""


class TestMain:
    def test_ensure_returns_zero(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        assert main(["ensure", str(root)]) == 0
        assert (root / "00_System").is_dir()

    def test_validate_returns_zero_when_valid(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        ensure_structure(root)
        assert main(["validate", str(root)]) == 0

    def test_validate_returns_one_when_invalid(self, tmp_path: Path) -> None:
        root = _make_root(tmp_path)
        assert main(["validate", str(root)]) == 1

    def test_returns_two_on_unusable_root(self, tmp_path: Path) -> None:
        assert main(["ensure", str(tmp_path / "does_not_exist")]) == 2
