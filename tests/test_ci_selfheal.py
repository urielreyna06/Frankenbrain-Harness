import json
import subprocess
from pathlib import Path

from src import ci_selfheal

FAKE_VALUE = "gh" + "p_" + "abcdefghijklmnopqrstuvwxyz" + "1234567890"


class FakeRun:
    def __init__(self, issue=None, missing_gh=False, create_url=None, branch="work"):
        self.calls = []
        self.issue = issue
        self.missing_gh = missing_gh
        self.bodies = []
        self.create_url = create_url or "https://github.com/owner/repo/issues/42"
        self.branch = branch

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        if argv[0] == "gh" and self.missing_gh:
            raise FileNotFoundError("gh")
        if "--body-file" in argv:
            self.bodies.append(Path(argv[argv.index("--body-file") + 1]).read_text())
        if argv[:3] == ["git", "remote", "get-url"]:
            return subprocess.CompletedProcess(
                argv, 0, "git@github.com:owner/repo.git\n", ""
            )
        if argv[:2] == ["git", "rev-parse"]:
            return subprocess.CompletedProcess(argv, 0, "abc1234\n", "")
        if argv[:3] == ["git", "branch", "--show-current"]:
            return subprocess.CompletedProcess(argv, 0, self.branch + "\n", "")
        if argv[:3] == ["gh", "issue", "list"]:
            return subprocess.CompletedProcess(
                argv, 0, json.dumps([self.issue] if self.issue else []), ""
            )
        if argv[:3] == ["gh", "issue", "create"]:
            return subprocess.CompletedProcess(argv, 0, self.create_url + "\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")


def report(tmp_path, capsys, fake, log=None, extra=()):
    path = tmp_path / "ci.log"
    path.write_text(
        log or "FAILED tests/test_x.py::test_case in 3.54s\n", encoding="utf-8"
    )
    code = ci_selfheal.main(
        ["report", "--log-file", str(path), "--source", "stop", *extra], run=fake
    )
    return code, json.loads(capsys.readouterr().out)


def test_creates_issue_with_redacted_log_and_triage(tmp_path, capsys):
    fake = FakeRun()
    log = (
        "FAILED tests/test_x.py::test_case in 3.54s\n"
        "would reformat src/x.py\n"
        'File "hooks/ci_check.py", line 12\n' + FAKE_VALUE + "\n"
    )
    code, result = report(tmp_path, capsys, fake, log)
    assert code == 0
    assert result["created"] is True
    assert result["issue"] == 42
    assert "hooks/ci_check.py" in result["protected"]
    assert "src/x.py" in result["paths"]
    assert "src/x.py" not in result["protected"]
    assert "ghp_" not in fake.bodies[0]
    assert result["key"] in fake.bodies[0]
    assert "```text" in fake.bodies[0]
    assert any(call[:3] == ["gh", "label", "create"] for call in fake.calls)


def test_existing_issue_gets_comment(tmp_path, capsys):
    key = ci_selfheal.dedupe_key("stop", "FAILED tests/test_x.py::test_case in 3.54s")
    fake = FakeRun(
        {
            "number": 7,
            "title": "old",
            "url": "https://github.com/owner/repo/issues/7",
            "body": f"Key: {key}\n",
        }
    )
    code, result = report(tmp_path, capsys, fake)
    assert code == 0
    assert result["created"] is False
    assert result["issue"] == 7
    assert any(call[:3] == ["gh", "issue", "comment"] for call in fake.calls)
    assert not any(call[:3] == ["gh", "issue", "create"] for call in fake.calls)
    listing = next(call for call in fake.calls if call[:3] == ["gh", "issue", "list"])
    assert "--search" not in listing
    assert listing[listing.index("--json") + 1] == "number,title,url,body"
    assert listing[listing.index("--limit") + 1] == "100"


def test_different_key_does_not_match(tmp_path, capsys):
    fake = FakeRun(
        {"number": 7, "title": "old", "url": "url", "body": "Key: abcdef123456\n"}
    )
    code, result = report(tmp_path, capsys, fake)
    assert code == 0
    assert result["created"] is True


def test_full_body_is_redacted(tmp_path, capsys):
    fake = FakeRun(branch=FAKE_VALUE)
    code, _ = report(tmp_path, capsys, fake)
    assert code == 0
    assert FAKE_VALUE not in fake.bodies[0]


def test_key_must_be_exact_marker(tmp_path, capsys):
    key = ci_selfheal.dedupe_key("stop", "FAILED tests/test_x.py::test_case in 3.54s")
    fake = FakeRun(
        {"number": 7, "title": "old", "url": "url", "body": f"Key: {key}extra\n"}
    )
    code, result = report(tmp_path, capsys, fake)
    assert code == 0
    assert result["created"] is True


def test_null_path_is_skipped_and_pseudo_path_ignored():
    paths, protected, warnings = ci_selfheal.triage_paths(
        'File "a\x00b.py"\nFile "<string>"\nwould reformat src/good.py'
    )
    assert paths == ["src/good.py"]
    assert protected == []
    assert warnings == []


def test_missing_protected_rule_warns_in_json(tmp_path, capsys, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    (config / "hardstop-policy.json").write_text('{"rules": []}', encoding="utf-8")
    monkeypatch.setattr(ci_selfheal, "REPO_ROOT", tmp_path)
    code, result = report(tmp_path, capsys, FakeRun(), extra=("--dry-run",))
    assert code == 0
    assert result["protected"] == []
    assert result["warning"]


def test_key_ignores_timestamps_durations_and_temp_paths():
    first = "FAILED C:/Users/u/AppData/Local/Temp/pytest-12/test_x.py::test_a at 2026-12-13 10:22:31 in 3.54s"
    second = "FAILED C:/Users/u/AppData/Local/Temp/pytest-99/test_x.py::test_a at 2026-12-14 11:44:01 in 8.21s"
    assert ci_selfheal.dedupe_key("stop", first) == ci_selfheal.dedupe_key(
        "stop", second
    )


def test_resolve_comments_and_closes(capsys):
    fake = FakeRun(
        {
            "number": 7,
            "title": "old",
            "url": "https://github.com/owner/repo/issues/7",
            "body": "Key: abcdef123456\n",
        }
    )
    code = ci_selfheal.main(
        ["resolve", "--key", "abcdef123456", "--commit", "abc1234"], run=fake
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out) == {"issue": 7, "closed": True}
    assert any(call[:3] == ["gh", "issue", "close"] for call in fake.calls)


def test_resolve_different_key_does_not_close(capsys):
    fake = FakeRun(
        {"number": 7, "title": "old", "url": "url", "body": "Key: 123456abcdef\n"}
    )
    code = ci_selfheal.main(
        ["resolve", "--key", "abcdef123456", "--commit", "abc1234"], run=fake
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out) == {"issue": None}
    assert not any(call[:3] == ["gh", "issue", "close"] for call in fake.calls)


def test_create_url_without_number_is_success(tmp_path, capsys):
    url = "https://github.com/owner/repo/issues/new"
    code, result = report(tmp_path, capsys, FakeRun(create_url=url))
    assert code == 0
    assert result["url"] == url
    assert result["issue"] is None
    assert result["warning"]


def test_invalid_resolve_identifiers_are_json_errors(capsys):
    for key, commit in (("bad", "abc1234"), ("abcdef123456", "bad")):
        code = ci_selfheal.main(
            ["resolve", "--repo", "owner/repo", "--key", key, "--commit", commit],
            run=FakeRun(),
        )
        assert code == 2
        assert "error" in json.loads(capsys.readouterr().out)


def test_log_read_error_does_not_expose_local_path(tmp_path, capsys):
    missing = tmp_path / "private" / "secret.log"
    code = ci_selfheal.main(
        ["report", "--log-file", str(missing), "--source", "stop"], run=FakeRun()
    )
    result = json.loads(capsys.readouterr().out)
    assert code == 2
    assert "secret.log" in result["error"]
    assert str(missing.parent) not in result["error"]


def test_missing_gh_is_json_error(tmp_path, capsys):
    code, result = report(tmp_path, capsys, FakeRun(missing_gh=True))
    assert code == 2
    assert "error" in result


def test_dry_run_has_no_gh_effects(tmp_path, capsys):
    fake = FakeRun()
    code, result = report(tmp_path, capsys, fake, extra=("--dry-run",))
    assert code == 0
    assert result["dry_run"] is True
    assert result["commands"]
    assert not any(call[0] == "gh" for call in fake.calls)


def test_remote_urls():
    assert ci_selfheal.parse_remote("https://github.com/a/b.git") == "a/b"
    assert ci_selfheal.parse_remote("git@github.com:a/b.git") == "a/b"


def test_log_bom_is_not_in_issue_title(tmp_path, capsys):
    fake = FakeRun()
    report(tmp_path, capsys, fake, "\ufeffFAILED tests/test_x.py::test_case\n")
    create = next(call for call in fake.calls if call[:3] == ["gh", "issue", "create"])
    assert "\ufeff" not in create[create.index("--title") + 1]


def test_triage_recognises_json_path_entries(tmp_path):
    root = Path(__file__).resolve().parent.parent
    log = (
        '{"path": "tests/test_ci_selfheal.py", "line": 57, "kind": "github-token"}\n'
        '{"path": "../outside.py", "line": 1}\n'
        '{"path": "<stdin>", "line": 1}\n'
    )
    paths, _, _ = ci_selfheal.triage_paths(log, root)
    assert paths == ["tests/test_ci_selfheal.py"]
