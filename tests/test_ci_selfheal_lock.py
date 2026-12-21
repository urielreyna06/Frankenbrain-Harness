import argparse
import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from src import ci_selfheal

LOG = "FAILED tests/test_x.py::test_case in 3.54s\n"
REPO = "owner/repo"


class SharedGh:
    """Thread-safe gh/git double that keeps issues like a real tracker."""

    def __init__(self, list_delay=0.0):
        self.issues = []
        self.creates = 0
        self.comments = 0
        self.list_delay = list_delay
        self.guard = threading.Lock()

    def __call__(self, argv, **kwargs):
        if argv[:3] == ["git", "rev-parse", "--short"]:
            return subprocess.CompletedProcess(argv, 0, "abc1234\n", "")
        if argv[:3] == ["git", "branch", "--show-current"]:
            return subprocess.CompletedProcess(argv, 0, "work\n", "")
        if argv[:3] == ["gh", "label", "create"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[:3] == ["gh", "issue", "list"]:
            with self.guard:
                snapshot = json.dumps(list(self.issues))
            # widen the list/create window: a stale snapshot is returned late
            time.sleep(self.list_delay)
            return subprocess.CompletedProcess(argv, 0, snapshot, "")
        if argv[:3] == ["gh", "issue", "create"]:
            body = Path(argv[argv.index("--body-file") + 1]).read_text()
            with self.guard:
                self.creates += 1
                number = 100 + self.creates
                self.issues.append(
                    {
                        "number": number,
                        "title": "t",
                        "url": f"https://github.com/{REPO}/issues/{number}",
                        "body": body,
                    }
                )
            return subprocess.CompletedProcess(
                argv, 0, f"https://github.com/{REPO}/issues/{number}\n", ""
            )
        if argv[:3] == ["gh", "issue", "comment"]:
            with self.guard:
                self.comments += 1
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("FBK_STATE_DIR", str(tmp_path / "state"))
    return tmp_path


def make_args(tmp_path, dry_run=False):
    path = tmp_path / "ci.log"
    path.write_text(LOG, encoding="utf-8")
    return argparse.Namespace(log_file=path, source="stop", repo=REPO, dry_run=dry_run)


def current_key():
    return ci_selfheal.dedupe_key("stop", ci_selfheal.first_error(LOG))


def test_concurrent_reports_create_once_and_comment_once(state):
    fake = SharedGh(list_delay=0.3)
    results = []
    errors = []

    def worker(args):
        try:
            results.append(ci_selfheal.report(args, fake))
        except Exception as exc:  # surfaced below
            errors.append(exc)

    # args (and ci.log) are prepared before launching, so threads never race on the file
    prepared = [make_args(state), make_args(state)]
    threads = [threading.Thread(target=worker, args=(a,)) for a in prepared]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert len(results) == 2
    assert fake.creates == 1
    assert fake.comments == 1
    assert sorted(r["created"] for r in results) == [False, True]
    assert len({r["issue"] for r in results}) == 1


def test_lock_file_uses_state_dir_and_hashed_name(state):
    key = current_key()
    with ci_selfheal.report_lock(REPO, key):
        files = list((state / "state" / "ci-locks").iterdir())
    assert len(files) == 1
    assert key not in files[0].name
    assert "owner" not in files[0].name


def test_repo_case_does_not_change_lock_key(state, monkeypatch):
    monkeypatch.setattr(ci_selfheal, "LOCK_WAIT", 0.2)
    key = current_key()
    with ci_selfheal.report_lock("owner/repo", key):
        with pytest.raises(ci_selfheal.CommandError):
            with ci_selfheal.report_lock("Owner/Repo", key):
                pass
    assert len(list((state / "state" / "ci-locks").iterdir())) == 1


def test_ewouldblock_counts_as_contention():
    import errno

    wouldblock = getattr(errno, "EWOULDBLOCK", errno.EAGAIN)
    assert wouldblock in ci_selfheal.CONTENTION_ERRNOS


def test_lock_is_released_on_exit(state):
    key = current_key()
    with ci_selfheal.report_lock(REPO, key):
        pass
    with ci_selfheal.report_lock(REPO, key):
        pass


def test_lock_is_released_after_error(state):
    key = current_key()
    with pytest.raises(RuntimeError):
        with ci_selfheal.report_lock(REPO, key):
            raise RuntimeError("boom")
    with ci_selfheal.report_lock(REPO, key):
        pass


def test_other_key_is_not_blocked(state, monkeypatch):
    monkeypatch.setattr(ci_selfheal, "LOCK_WAIT", 0.2)
    with ci_selfheal.report_lock(REPO, current_key()):
        with ci_selfheal.report_lock(REPO, "another-key"):
            pass


def test_contention_times_out_with_command_error(state, monkeypatch):
    monkeypatch.setattr(ci_selfheal, "LOCK_WAIT", 0.3)
    fake = SharedGh()
    start = time.monotonic()
    with ci_selfheal.report_lock(REPO, current_key()):
        with pytest.raises(ci_selfheal.CommandError):
            ci_selfheal.report(make_args(state), fake)
    assert time.monotonic() - start < 10
    assert fake.creates == 0
    assert fake.comments == 0


def test_dry_run_ignores_lock(state, monkeypatch):
    monkeypatch.setattr(ci_selfheal, "LOCK_WAIT", 0.3)
    fake = SharedGh()
    with ci_selfheal.report_lock(REPO, current_key()):
        result = ci_selfheal.report(make_args(state, dry_run=True), fake)
    assert result["dry_run"] is True
    assert fake.creates == 0


def test_dry_run_alone_does_not_touch_state_dir(state):
    result = ci_selfheal.report(make_args(state, dry_run=True), SharedGh())
    assert result["dry_run"] is True
    assert not (state / "state").exists()
