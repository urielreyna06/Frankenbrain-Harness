"""B21 T2: delegation scope gate (cwd/repo/allowlist, symlink escape)."""

from __future__ import annotations

import os

import pytest

from src.delegate_scope import ScopeError, check_scope, guarded_run
from tests.fixtures_delegate import FakeRun, make_repos, porcelain, tree_hash


def test_cwd_equal_to_repo_root_is_allowed(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    cwd, repo = check_scope(repo_a, repo_a, [repo_a])
    assert cwd == repo == repo_a.resolve()


def test_nested_subdir_cwd_is_allowed(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    sub = repo_a / "pkg" / "deep"
    sub.mkdir(parents=True)
    cwd, repo = check_scope(sub, repo_a, [repo_a])
    assert cwd == sub.resolve()
    assert repo == repo_a.resolve()


@pytest.mark.usefixtures("require_symlinks")
def test_repo_symlink_to_allowed_repo_is_allowed_after_resolve(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    link = tmp_path / "link_a"
    link.symlink_to(repo_a, target_is_directory=True)
    cwd, repo = check_scope(link, link, [repo_a])
    assert cwd == repo == repo_a.resolve()


def test_repo_not_in_allowlist_rejected(tmp_path):
    repo_a, repo_b, _ = make_repos(tmp_path)
    with pytest.raises(ScopeError) as exc:
        check_scope(repo_b, repo_b, [repo_a])
    assert exc.value.reason == "repo_not_allowed"


@pytest.mark.usefixtures("require_symlinks")
def test_symlink_escape_rejected(tmp_path):
    repo_a, _, external = make_repos(tmp_path)
    (repo_a / "escape").symlink_to(external, target_is_directory=True)
    with pytest.raises(ScopeError) as exc:
        check_scope(repo_a / "escape", repo_a, [repo_a])
    assert exc.value.reason == "symlink_escape"


def test_cwd_outside_repo_rejected(tmp_path):
    repo_a, repo_b, _ = make_repos(tmp_path)
    with pytest.raises(ScopeError) as exc:
        check_scope(repo_b, repo_a, [repo_a, repo_b])
    assert exc.value.reason == "cwd_outside_repo"


def test_missing_cwd_rejected(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    with pytest.raises(ScopeError) as exc:
        check_scope(repo_a / "nope", repo_a, [repo_a])
    assert exc.value.reason == "cwd_missing"


@pytest.mark.parametrize("case", ["missing", "outside", "not_allowed", "escape"])
def test_invalid_cwd_means_zero_cli_calls_and_zero_repo_changes(
    tmp_path, case, request
):
    repo_a, repo_b, external = make_repos(tmp_path)
    if case == "escape":
        request.getfixturevalue("require_symlinks")
        (repo_a / "escape").symlink_to(external, target_is_directory=True)
    cwd, repo, allow = {
        "missing": (repo_a / "nope", repo_a, [repo_a]),
        "outside": (repo_b, repo_a, [repo_a, repo_b]),
        "not_allowed": (repo_b, repo_b, [repo_a]),
        "escape": (repo_a / "escape", repo_a, [repo_a]),
    }[case]
    before = [(tree_hash(r), porcelain(r)) for r in (repo_a, repo_b, external)]
    run = FakeRun("ok")
    with pytest.raises(ScopeError):
        guarded_run(run, ["cli"], cwd=cwd, repo=repo, allowlist=allow)
    assert run.calls == 0
    after = [(tree_hash(r), porcelain(r)) for r in (repo_a, repo_b, external)]
    assert after == before


def test_valid_scope_invokes_run_once_with_resolved_cwd(tmp_path):
    repo_a, _, _ = make_repos(tmp_path)
    run = FakeRun("ok")
    guarded_run(run, ["cli"], cwd=repo_a, repo=repo_a, allowlist=[repo_a], timeout=5)
    assert run.calls == 1
    assert run.cwds == [str(repo_a.resolve())]


# --- B22: linked worktrees of allowlisted repos ----------------------------


def _fake_worktree(tmp_path, main_name="main", wt_name="wt", name="n1"):
    """Build a fake main repo + linked worktree with a valid back-pointer."""
    main = tmp_path / main_name
    admin = main / ".git" / "worktrees" / name
    admin.mkdir(parents=True)
    wt = tmp_path / wt_name
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {admin}\n")
    (admin / "gitdir").write_text(f"{wt / '.git'}\n")
    return main.resolve(), wt, admin


def test_linked_worktree_of_allowlisted_repo_is_allowed(tmp_path):
    main, wt, _ = _fake_worktree(tmp_path)
    cwd, repo = check_scope(wt, wt, [main])
    assert cwd == repo == wt.resolve()


def test_linked_worktree_subdir_cwd_is_allowed(tmp_path):
    main, wt, _ = _fake_worktree(tmp_path)
    sub = wt / "src"
    sub.mkdir()
    cwd, repo = check_scope(sub, wt, [main])
    assert cwd == sub.resolve() and repo == wt.resolve()


def test_forged_git_file_without_backpointer_is_refused(tmp_path):
    main, wt, admin = _fake_worktree(tmp_path)
    (admin / "gitdir").unlink()
    with pytest.raises(ScopeError) as err:
        check_scope(wt, wt, [main])
    assert err.value.reason == "repo_not_allowed"


def test_backpointer_to_another_path_is_refused(tmp_path):
    main, wt, admin = _fake_worktree(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (admin / "gitdir").write_text(f"{other / '.git'}\n")
    with pytest.raises(ScopeError) as err:
        check_scope(wt, wt, [main])
    assert err.value.reason == "repo_not_allowed"


def test_worktree_of_non_allowlisted_main_is_refused(tmp_path):
    main, wt, _ = _fake_worktree(tmp_path)
    allowed = tmp_path / "unrelated"
    allowed.mkdir()
    with pytest.raises(ScopeError) as err:
        check_scope(wt, wt, [allowed])
    assert err.value.reason == "repo_not_allowed"


def test_gitdir_not_under_worktrees_dir_is_refused(tmp_path):
    main, wt, _ = _fake_worktree(tmp_path)
    (wt / ".git").write_text(f"gitdir: {main / '.git'}\n")
    with pytest.raises(ScopeError) as err:
        check_scope(wt, wt, [main])
    assert err.value.reason == "repo_not_allowed"


def test_git_directory_not_file_is_refused(tmp_path):
    main, _, _ = _fake_worktree(tmp_path)
    plain = tmp_path / "plain"
    (plain / ".git").mkdir(parents=True)
    with pytest.raises(ScopeError) as err:
        check_scope(plain, plain, [main])
    assert err.value.reason == "repo_not_allowed"


def test_relative_gitdir_pointers_are_resolved_against_their_own_dirs(tmp_path):
    main, wt, admin = _fake_worktree(tmp_path)
    (wt / ".git").write_text(f"gitdir: {os.path.relpath(admin, wt)}\n")
    (admin / "gitdir").write_text(f"{os.path.relpath(wt / '.git', admin)}\n")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    cwd0 = os.getcwd()
    os.chdir(elsewhere)  # a cwd-relative resolve would miss the admin dir
    try:
        cwd, repo = check_scope(wt, wt, [main])
    finally:
        os.chdir(cwd0)
    assert cwd == repo == wt.resolve()


@pytest.mark.usefixtures("require_symlinks")
def test_git_file_that_is_a_symlink_is_refused(tmp_path):
    main, wt, admin = _fake_worktree(tmp_path)
    real = tmp_path / "real_git_file"
    (wt / ".git").rename(real)
    (wt / ".git").symlink_to(real)
    with pytest.raises(ScopeError) as err:
        check_scope(wt, wt, [main])
    assert err.value.reason == "repo_not_allowed"
