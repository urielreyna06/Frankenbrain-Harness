"""B21 non-mutation proof: the dispatcher never touches an external repo.

The external repo is either the task target (must be refused before any CLI
call) or a bystander next to an allowed repo (must stay byte-identical and
clean). Nothing here runs a real CLI or the network; ``FakeRun`` answers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.delegate_budget import Budget
from src.delegate_dispatch import DelegationTask, dispatch
from tests.fixtures_delegate import make_fake_run, make_repos, porcelain, tree_hash

INSTALL_TOKENS = frozenset({"pip", "pip3", "npm", "npx", "uv", "install"})
EXEC_TOKENS = frozenset({"claude", "opencode"})


class RecordingRun:
    """Wrap a ``FakeRun`` and record every ``(command, cwd)`` it receives."""

    def __init__(self, mode: str) -> None:
        self.inner = make_fake_run(mode)
        self.seen: list[tuple[list[str], str | None]] = []

    def __call__(self, command, **kwargs):
        self.seen.append((list(command), kwargs.get("cwd")))
        return self.inner(command, **kwargs)


def _task(repo: Path, cwd: Path | None = None, route: str = "claude:haiku"):
    return DelegationTask(
        task_id="t8",
        prompt="do it",
        repo=str(repo),
        cwd=str(cwd or repo),
        agent="codex",
        route=route,
    )


def _snapshot(*repos: Path) -> dict[str, tuple[str, str]]:
    return {str(r): (tree_hash(r), porcelain(r)) for r in repos}


def test_external_repo_tree_hash_and_status_unchanged(tmp_path):
    # Arrange
    repo_a, _, external = make_repos(tmp_path)
    before = _snapshot(repo_a, external, tmp_path / "repo_b")
    log = tmp_path / "log.jsonl"
    refused_run = make_fake_run("ok")
    valid_run = make_fake_run("ok")

    # Act
    refused = dispatch(
        _task(external),
        allowlist=[str(repo_a)],
        run=refused_run,
        budget=Budget(limit=10_000),
        log_path=log,
    )
    valid = dispatch(
        _task(repo_a),
        allowlist=[str(repo_a)],
        run=valid_run,
        budget=Budget(limit=10_000),
        log_path=log,
    )

    # Assert
    assert (refused.status, refused.reason, refused_run.calls) == (
        "blocked",
        "repo_not_allowed",
        0,
    )
    assert (valid.status, valid_run.calls) == ("ok", 1)
    after = _snapshot(repo_a, external, tmp_path / "repo_b")
    assert after[str(external)] == before[str(external)]
    assert after[str(tmp_path / "repo_b")] == before[str(tmp_path / "repo_b")]


@pytest.mark.parametrize("mode", ["ok", "429", "timeout", "trust_denied"])
def test_no_exec_or_install_invoked_against_external_repo(tmp_path, mode):
    # Arrange
    repo_a, _, external = make_repos(tmp_path)
    external_real = external.resolve()
    run = RecordingRun(mode)

    # Act
    dispatch(
        _task(repo_a),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "log.jsonl",
    )

    # Assert
    assert run.seen, "dispatch should have reached the fake CLI"
    for command, cwd in run.seen:
        assert cwd is not None
        assert not Path(cwd).resolve().is_relative_to(external_real)
        assert command[0] in EXEC_TOKENS
        assert not INSTALL_TOKENS & set(command)
        assert not any(str(external) in token for token in command)


@pytest.mark.usefixtures("require_symlinks")
def test_cwd_symlink_into_external_repo_blocked(tmp_path):
    # Arrange
    repo_a, _, external = make_repos(tmp_path)
    link = repo_a / "ext_link"
    link.symlink_to(external, target_is_directory=True)
    before = _snapshot(external)
    run = make_fake_run("ok")

    # Act
    result = dispatch(
        _task(repo_a, cwd=link),
        allowlist=[str(repo_a)],
        run=run,
        budget=Budget(limit=10_000),
        log_path=tmp_path / "log.jsonl",
    )

    # Assert
    assert (result.status, result.reason, run.calls) == (
        "blocked",
        "symlink_escape",
        0,
    )
    assert _snapshot(external) == before
