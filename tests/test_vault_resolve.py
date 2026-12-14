"""Tests for src/vault_resolve.py -- one vault resolution chain, honest errors."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.vault_resolve import (
    VaultProblem,
    describe_resolution,
    main,
    resolve_vault,
    resolve_vault_arg,
)


def _make_vault(root: Path) -> Path:
    (root / "00_System").mkdir(parents=True)
    (root / "20_Checkpoints").mkdir()
    return root


# --- precedence -----------------------------------------------------------


def test_explicit_argument_wins_over_the_environment(tmp_path, monkeypatch):
    # Arrange
    chosen = _make_vault(tmp_path / "chosen")
    other = _make_vault(tmp_path / "other")
    monkeypatch.setenv("VAULT_ROOT", str(other))

    # Act
    resolved = resolve_vault(str(chosen))

    # Assert
    assert resolved == chosen


def test_environment_is_used_when_no_argument_is_given(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    assert resolve_vault(None) == vault


def test_falls_back_to_the_configured_default(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    monkeypatch.delenv("VAULT_ROOT", raising=False)
    monkeypatch.setattr("src.vault_resolve.DEFAULT_VAULT", vault)

    assert resolve_vault(None) == vault


# --- the diagnosis, which is the point ------------------------------------


def test_a_missing_vault_is_reported_as_a_missing_vault(tmp_path, monkeypatch):
    """Today this surfaces as 'Note not found: /no/existe/00_System/x.md',
    which blames the note and sends you hunting for the wrong thing."""
    monkeypatch.delenv("VAULT_ROOT", raising=False)

    with pytest.raises(VaultProblem) as excinfo:
        resolve_vault(str(tmp_path / "nope"))

    message = str(excinfo.value)
    assert "does not exist" in message
    assert "nope" in message


def test_the_error_names_which_source_chose_the_path(tmp_path, monkeypatch):
    """Knowing it came from VAULT_ROOT is the difference between fixing it in
    one second and editing the wrong thing."""
    monkeypatch.setenv("VAULT_ROOT", str(tmp_path / "ghost"))

    with pytest.raises(VaultProblem) as excinfo:
        resolve_vault(None)

    assert "VAULT_ROOT" in str(excinfo.value)


def test_the_error_names_the_explicit_flag_when_that_was_the_source(tmp_path):
    with pytest.raises(VaultProblem) as excinfo:
        resolve_vault(str(tmp_path / "ghost"))

    assert "--vault" in str(excinfo.value)


def test_a_directory_that_is_not_a_vault_is_reported_distinctly(tmp_path):
    # Arrange -- exists, but has none of the vault's structure
    plain = tmp_path / "just-a-folder"
    plain.mkdir()

    # Act / Assert
    with pytest.raises(VaultProblem) as excinfo:
        resolve_vault(str(plain))

    assert "does not look like a vault" in str(excinfo.value)
    assert "00_System" in str(excinfo.value)


def test_a_file_where_a_directory_belongs_is_reported(tmp_path):
    target = tmp_path / "afile"
    target.write_text("x", encoding="utf-8")

    with pytest.raises(VaultProblem) as excinfo:
        resolve_vault(str(target))

    assert "not a directory" in str(excinfo.value)


# --- describing the resolution (used by the status command) ---------------


def test_describe_resolution_reports_the_winning_source(tmp_path, monkeypatch):
    vault = _make_vault(tmp_path / "v")
    monkeypatch.setenv("VAULT_ROOT", str(vault))

    resolution = describe_resolution(None)

    assert resolution.source == "VAULT_ROOT"
    assert resolution.path == vault
    assert resolution.problem is None


def test_describe_resolution_returns_the_problem_instead_of_raising(tmp_path):
    resolution = describe_resolution(str(tmp_path / "ghost"))

    assert resolution.problem is not None
    assert resolution.source == "--vault"


def test_default_source_names_the_workspace_descriptor(tmp_path, monkeypatch):
    """The fallback source is labelled by the descriptor (B19/M2), not a
    hardcoded 'built-in default'."""
    vault = _make_vault(tmp_path / "v")
    monkeypatch.delenv("VAULT_ROOT", raising=False)
    monkeypatch.setattr("src.vault_resolve.DEFAULT_VAULT", vault)
    monkeypatch.setattr(
        "src.vault_resolve.DEFAULT_VAULT_SOURCE", "the workspace descriptor"
    )

    resolution = describe_resolution(None)

    assert resolution.source == "the workspace descriptor"
    assert resolution.path == vault


# --- resolve_vault_arg: the one call every CLI entry point uses (T03) ------


def test_resolve_vault_arg_precedence_table(tmp_path, monkeypatch):
    """Explicit argument wins over VAULT_ROOT, which wins over the default."""
    explicit = _make_vault(tmp_path / "explicit")
    env = _make_vault(tmp_path / "env")
    default = _make_vault(tmp_path / "default")
    monkeypatch.setenv("VAULT_ROOT", str(env))
    monkeypatch.setattr("src.vault_resolve.DEFAULT_VAULT", default)

    assert resolve_vault_arg(str(explicit)) == explicit
    assert resolve_vault_arg(None) == env


def test_resolve_vault_arg_does_not_validate_the_path(tmp_path, monkeypatch):
    """A reader that is about to fail with its own error must not be
    pre-empted by a vault check (T03)."""
    plain = tmp_path / "just-a-folder"
    plain.mkdir()
    monkeypatch.delenv("VAULT_ROOT", raising=False)
    monkeypatch.setattr("src.vault_resolve.DEFAULT_VAULT", plain)

    assert resolve_vault_arg(None) == plain


def test_cli_resolves_descriptor_from_selected_core(tmp_path, monkeypatch, capsys):
    core = tmp_path / "core"
    descriptor = core / ".frankenbrain" / "frankenbrain-workspace.yaml"
    descriptor.parent.mkdir(parents=True)
    vault = _make_vault(tmp_path / "vault with spaces")
    descriptor.write_text(
        f'repos:\n  vault:\n    local_path: "{vault.as_posix()}"\n', encoding="utf-8"
    )
    monkeypatch.delenv("VAULT_ROOT", raising=False)

    assert main(["--print", "--core-root", str(core)]) == 0
    assert capsys.readouterr().out.strip() == str(vault)
