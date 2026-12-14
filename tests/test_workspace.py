"""Tests for src/workspace.py -- the descriptor is the source of truth for the
default vault (B19/M2)."""

from __future__ import annotations

from pathlib import Path

from src import workspace


def _make_vault(path: Path) -> Path:
    (path / "00_System").mkdir(parents=True)
    return path


def _write_descriptor(root: Path, local_path: str) -> Path:
    descriptor = root / workspace.DESCRIPTOR_RELATIVE_PATH
    descriptor.parent.mkdir(parents=True, exist_ok=True)
    descriptor.write_text(
        f"repos:\n  vault:\n    local_path: {local_path}\n", encoding="utf-8"
    )
    return descriptor


def test_descriptor_declared_vault_is_used(tmp_path):
    vault = _make_vault(tmp_path / "vault")
    _write_descriptor(tmp_path, str(vault))

    resolved, source = workspace.resolve_default_vault(tmp_path)

    assert resolved == vault
    assert source == workspace.DESCRIPTOR_SOURCE


def test_relative_descriptor_path_resolves_against_core_root(tmp_path):
    vault = _make_vault(tmp_path.parent / "sibling-vault")
    _write_descriptor(tmp_path, "../sibling-vault")

    resolved, _ = workspace.resolve_default_vault(tmp_path)

    assert resolved == vault


def test_missing_descriptor_falls_back_to_legacy(tmp_path):
    resolved, source = workspace.resolve_default_vault(tmp_path)

    assert resolved == workspace.LEGACY_DEFAULT_VAULT
    assert source == workspace.FALLBACK_SOURCE


def test_descriptor_pointing_to_nowhere_falls_back(tmp_path):
    _write_descriptor(tmp_path, "/no/such/vault")

    resolved, source = workspace.resolve_default_vault(tmp_path)

    assert resolved == workspace.LEGACY_DEFAULT_VAULT
    assert source == workspace.FALLBACK_SOURCE


def test_descriptor_pointing_to_a_non_vault_falls_back(tmp_path):
    (tmp_path / "plain-dir").mkdir()
    _write_descriptor(tmp_path, "plain-dir")

    resolved, source = workspace.resolve_default_vault(tmp_path)

    assert resolved == workspace.LEGACY_DEFAULT_VAULT
    assert source == workspace.FALLBACK_SOURCE


def test_malformed_descriptor_falls_back(tmp_path):
    descriptor = tmp_path / workspace.DESCRIPTOR_RELATIVE_PATH
    descriptor.parent.mkdir(parents=True)
    descriptor.write_text("repos: [unclosed\n", encoding="utf-8")

    resolved, source = workspace.resolve_default_vault(tmp_path)

    assert resolved == workspace.LEGACY_DEFAULT_VAULT
    assert source == workspace.FALLBACK_SOURCE


def test_empty_descriptor_falls_back(tmp_path):
    descriptor = tmp_path / workspace.DESCRIPTOR_RELATIVE_PATH
    descriptor.parent.mkdir(parents=True)
    descriptor.write_text("", encoding="utf-8")

    resolved, source = workspace.resolve_default_vault(tmp_path)

    assert resolved == workspace.LEGACY_DEFAULT_VAULT
    assert source == workspace.FALLBACK_SOURCE


def test_declared_vault_is_none_when_descriptor_is_absent(tmp_path):
    assert workspace.declared_vault(tmp_path) is None


def test_declared_vault_resolves_relative_paths_against_the_root(tmp_path):
    _write_descriptor(tmp_path, "../sibling-vault")

    assert (
        workspace.declared_vault(tmp_path)
        == (tmp_path.parent / "sibling-vault").resolve()
    )


def _write_descriptor_with_telemetry(
    root: Path, local_path: str, telemetry: str
) -> Path:
    descriptor = root / workspace.DESCRIPTOR_RELATIVE_PATH
    descriptor.parent.mkdir(parents=True, exist_ok=True)
    descriptor.write_text(
        f"repos:\n  vault:\n    local_path: {local_path}\n"
        f"defaults:\n  runtime: ollama\n  telemetry:\n    backend: file\n"
        f"    path: {telemetry}\n",
        encoding="utf-8",
    )
    return descriptor


def test_declared_telemetry_path_resolves_against_the_vault(tmp_path):
    vault = _make_vault(tmp_path / "vault")
    _write_descriptor_with_telemetry(
        tmp_path, str(vault), ".frankenbrain/telemetry.jsonl"
    )

    assert (
        workspace.declared_telemetry_path(tmp_path)
        == (vault / ".frankenbrain" / "telemetry.jsonl").resolve()
    )


def test_declared_telemetry_path_is_none_when_descriptor_is_absent(tmp_path):
    assert workspace.declared_telemetry_path(tmp_path) is None


def test_declared_telemetry_path_is_none_when_telemetry_is_undeclared(tmp_path):
    vault = _make_vault(tmp_path / "vault")
    _write_descriptor(tmp_path, str(vault))

    assert workspace.declared_telemetry_path(tmp_path) is None


def test_resolve_default_telemetry_path_uses_descriptor(tmp_path):
    vault = _make_vault(tmp_path / "vault")
    _write_descriptor_with_telemetry(
        tmp_path, str(vault), ".frankenbrain/telemetry.jsonl"
    )

    resolved, source = workspace.resolve_default_telemetry_path(tmp_path)

    assert resolved == (vault / ".frankenbrain" / "telemetry.jsonl").resolve()
    assert source == workspace.DESCRIPTOR_SOURCE


def test_resolve_default_telemetry_path_falls_back_without_descriptor(tmp_path):
    resolved, source = workspace.resolve_default_telemetry_path(tmp_path)

    assert (
        resolved == workspace.LEGACY_DEFAULT_VAULT / ".frankenbrain" / "telemetry.jsonl"
    )
    assert source == workspace.FALLBACK_SOURCE


def test_declared_runtime_reads_descriptor_defaults(tmp_path):
    vault = _make_vault(tmp_path / "vault")
    _write_descriptor_with_telemetry(
        tmp_path, str(vault), ".frankenbrain/telemetry.jsonl"
    )

    assert workspace.declared_runtime(tmp_path) == "ollama"


def test_declared_runtime_is_none_when_undeclared(tmp_path):
    vault = _make_vault(tmp_path / "vault")
    _write_descriptor(tmp_path, str(vault))

    assert workspace.declared_runtime(tmp_path) is None
