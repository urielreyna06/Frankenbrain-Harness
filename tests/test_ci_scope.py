"""Session scoping for the CI Stop hook: other sessions' untracked files."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from src import ci_scope

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git unavailable")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "add", "tracked.py")
    _git(
        root,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "-m",
        "init",
    )
    (root / "tracked.py").write_text("x = 2\n", encoding="utf-8")
    (root / "mine.py").write_text("a = 1\n", encoding="utf-8")
    (root / "theirs.py").write_text("b = 1\n", encoding="utf-8")
    return root


PATHS = ["tracked.py", "mine.py", "theirs.py"]


def test_session_marker_roundtrip(tmp_path):
    assert ci_scope.read_session_start(tmp_path, "s1") is None
    ci_scope.write_session_start(tmp_path, "s1", 123.5)
    assert ci_scope.read_session_start(tmp_path, "s1") == 123.5
    assert (tmp_path / "ci-sessions" / "s1.json").is_file()


def test_record_touched_keeps_start_and_normalizes(tmp_path):
    ci_scope.write_session_start(tmp_path, "s1", 10.0)
    ci_scope.record_touched(tmp_path, "s1", "src\\a.py")
    ci_scope.record_touched(tmp_path, "s1", "src/a.py")
    assert ci_scope.touched_paths(tmp_path, "s1") == {"src/a.py"}
    assert ci_scope.read_session_start(tmp_path, "s1") == 10.0


def test_unreadable_or_unsafe_state_is_fail_closed(tmp_path):
    marker = tmp_path / "ci-sessions"
    marker.mkdir()
    (marker / "bad.json").write_text("{not json", encoding="utf-8")
    assert ci_scope.read_session_start(tmp_path, "bad") is None
    assert ci_scope.touched_paths(tmp_path, "bad") == set()
    assert ci_scope.read_session_start(tmp_path, "../x") is None
    ci_scope.record_touched(tmp_path, "../x", "a.py")
    assert not (tmp_path.parent / "x.json").exists()


def test_untracked_untouched_is_foreign_tracked_always_own(repo):
    own, foreign = ci_scope.split_scope(repo, PATHS, 1.0, touched={"mine.py"})
    assert own == ["tracked.py", "mine.py"]
    assert foreign == ["theirs.py"]


def test_touched_absolute_path_matches(repo):
    touched = {(repo / "mine.py").resolve().as_posix()}
    own, foreign = ci_scope.split_scope(repo, PATHS, 1.0, touched=touched)
    assert "mine.py" in own and foreign == ["theirs.py"]


def test_fail_closed_without_session_state(repo):
    assert ci_scope.split_scope(repo, PATHS, 1.0, touched=None) == (PATHS, [])
    assert ci_scope.split_scope(repo, PATHS, None, touched={"mine.py"}) == (PATHS, [])


def test_format_foreign_note():
    assert ci_scope.format_foreign_note([]) == ""
    note = ci_scope.format_foreign_note(["a.py", "b.py"])
    assert note == (
        "Archivos ajenos (otra sesión, no tocados, no bloquean): a.py, b.py"
    )


def test_record_touched_is_append_only_and_survives_bad_lines(tmp_path):
    for name in ("a.py", "b.py", "a.py"):
        ci_scope.record_touched(tmp_path, "s1", name)
    with (tmp_path / "ci-sessions" / "s1.touched").open("a") as handle:
        handle.write("garbage\n")
    assert ci_scope.touched_paths(tmp_path, "s1") == {"a.py", "b.py"}


@pytest.mark.skipif(os.name != "nt", reason="case-insensitive filesystem")
def test_touched_match_is_case_insensitive_on_windows(repo):
    own, foreign = ci_scope.split_scope(repo, PATHS, 1.0, touched={"MINE.py"})
    assert "mine.py" in own and foreign == ["theirs.py"]


def test_git_failure_treats_path_as_tracked(repo, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("git missing")

    monkeypatch.setattr(ci_scope.subprocess, "run", boom)
    assert ci_scope.split_scope(repo, PATHS, 1.0, touched=set()) == (PATHS, [])


def test_git_error_exit_code_is_not_untracked(repo, monkeypatch):
    def rc128(*args, **kwargs):
        return subprocess.CompletedProcess(args, 128, b"", b"fatal")

    monkeypatch.setattr(ci_scope.subprocess, "run", rc128)
    assert ci_scope.split_scope(repo, PATHS, 1.0, touched=set()) == (PATHS, [])


def test_unreadable_touched_file_returns_none_and_fails_closed(
    tmp_path, repo, monkeypatch
):
    assert ci_scope.touched_paths(tmp_path, "nofile") == set()
    ci_scope.record_touched(tmp_path, "s1", "mine.py")

    def deny(self, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_text", deny)
    touched = ci_scope.touched_paths(tmp_path, "s1")
    assert touched is None
    assert ci_scope.split_scope(repo, PATHS, 1.0, touched=touched) == (PATHS, [])
