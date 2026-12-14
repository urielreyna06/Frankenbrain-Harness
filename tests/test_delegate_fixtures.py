"""Tests for the B21 delegation fixtures (fake CLI and external git repos)."""

from __future__ import annotations

import json
import subprocess

import pytest

from tests.fixtures_delegate import (
    FakeRun,
    make_fake_run,
    make_repos,
    porcelain,
    tree_hash,
)


def _call(fake: FakeRun, **kwargs):
    return fake(["claude", "-p", "hola"], **kwargs)


def test_ok_mode_returns_zero_with_json_stdout():
    # Arrange
    fake = make_fake_run("ok")

    # Act
    result = _call(fake)

    # Assert
    assert result.returncode == 0
    assert json.loads(result.stdout)["result"] == "ok"
    assert result.stderr == ""


def test_429_mode_returns_rate_limit_stderr():
    # Arrange
    fake = make_fake_run("429")

    # Act
    result = _call(fake)

    # Assert
    assert result.returncode != 0
    assert "Error: 429 rate_limit_error" in result.stderr


def test_trust_denied_mode_returns_workspace_trust_stderr():
    # Arrange
    fake = make_fake_run("trust_denied")

    # Act
    result = _call(fake)

    # Assert
    assert result.returncode != 0
    assert "Error: workspace trust required" in result.stderr


def test_malformed_json_mode_returns_zero_with_invalid_stdout():
    # Arrange
    fake = make_fake_run("malformed_json")

    # Act
    result = _call(fake)

    # Assert
    assert result.returncode == 0
    assert result.stdout == "{not json"
    with pytest.raises(json.JSONDecodeError):
        json.loads(result.stdout)


def test_nonzero_mode_returns_one_with_boom_stderr():
    # Arrange
    fake = make_fake_run("nonzero")

    # Act
    result = _call(fake)

    # Assert
    assert result.returncode == 1
    assert result.stderr == "boom"


def test_timeout_mode_raises_timeout_expired():
    # Arrange
    fake = make_fake_run("timeout")

    # Act / Assert
    with pytest.raises(subprocess.TimeoutExpired):
        _call(fake, timeout=1)


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError):
        make_fake_run("not-a-mode")


def test_fake_counts_every_call_including_timeouts():
    # Arrange
    fake = make_fake_run("timeout")

    # Act
    for _ in range(2):
        with pytest.raises(subprocess.TimeoutExpired):
            _call(fake, timeout=1)

    # Assert
    assert fake.calls == 2


def test_fake_records_cwd_passed_by_caller(tmp_path):
    # Arrange
    fake = make_fake_run("ok")

    # Act
    _call(fake, cwd=str(tmp_path))
    _call(fake)

    # Assert
    assert fake.cwds == [str(tmp_path), None]


def test_make_repos_creates_three_git_repos_with_clean_status(tmp_path):
    # Act
    repos = make_repos(tmp_path)

    # Assert
    assert len(repos) == 3
    assert len({p.resolve() for p in repos}) == 3
    for repo in repos:
        assert (repo / ".git").is_dir()
        assert porcelain(repo) == ""


def test_tree_hash_is_stable_when_nothing_changes(tmp_path):
    # Arrange
    repo = make_repos(tmp_path)[0]

    # Act
    first = tree_hash(repo)
    second = tree_hash(repo)

    # Assert
    assert first == second


def test_tree_hash_changes_when_file_is_edited(tmp_path):
    # Arrange
    repo = make_repos(tmp_path)[0]
    before = tree_hash(repo)
    target = next(p for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts)

    # Act
    target.write_text("editado\n", encoding="utf-8")

    # Assert
    assert tree_hash(repo) != before


def test_porcelain_is_empty_when_nothing_changes_and_reports_edit(tmp_path):
    # Arrange
    repo = make_repos(tmp_path)[0]
    target = next(p for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts)

    # Act
    unchanged = porcelain(repo)
    target.write_text("editado\n", encoding="utf-8")
    edited = porcelain(repo)

    # Assert
    assert unchanged == ""
    assert target.name in edited
